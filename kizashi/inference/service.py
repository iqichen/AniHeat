# -*- coding: utf-8 -*-
"""serve.py 用的续作曲线服务：后台算、磁盘缓存、接口数据。

- 番剧表按库版本读取（kizashi.inference.build）。
- 启动后后台线程先找缓存（训练表进模型的列、今日、模型、算法版本都一样才算命中），没有就算一遍。
- 计算放在子进程里跑（python -m kizashi.inference.build），不占服务进程的线程，也不在多线程进程里 fork。
- 之后每分钟看一次：库文件或模型文件变了就算指纹，指纹变了或北京时间跨天了就重算。
  重算期间旧结果照常返回，算好后整体换上。
- 还没有结果时接口返回 202 {"status": "computing"}。
"""
from __future__ import annotations

from backend.lib import manual_lists
from backend.rank.names_db import ban_label
import datetime
import hashlib
import json
import os
import pickle
import subprocess
import sys
import threading
import time
from pathlib import Path

from backend.lib import timeutil

from kizashi.version import MODEL_NAME, model_info
from .build import ANIME_DB, SEQ_PATH, ENGINE_VERSION, MODEL_PATH
from .build import rows_digest

FJSYS_DIR = Path(__file__).resolve().parents[2]
CACHE_DIR = os.path.join(FJSYS_DIR, "cache", "curve")
CHECK_SEC = 60   # 每分钟看一次修改时间和大小。库指纹、模型或北京时间的日期变了才重算
RETRY_SEC = 300          # 算失败后多久再试（文件变了会立刻再试）
BUILD_TIMEOUT_SEC = 600
KEEP_CACHES = 3
SPARK_POINTS = 16  # 列表小曲线的采样点数，60px 宽够看形状
DETAIL_DAILY_MAX = 1500  # 超过这么多天，完结一周后按周取点


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _r(x, nd=5):
    return None if x is None else round(float(x), nd)


def _spark(p) -> list:
    n = len(p)
    if n <= SPARK_POINTS:
        idx = range(n)
    else:
        idx = sorted({round(i * (n - 1) / (SPARK_POINTS - 1)) for i in range(SPARK_POINTS)})
    return [_r(p[i], 4) for i in idx]


def _detail_days(item: dict, n: int) -> list:
    """逐日；太长就在完结一周后按周取点。开播、完结、宣布、今日这几天一定在。"""
    if n <= DETAIL_DAILY_MAX:
        return list(range(n))
    daily_until = min(n - 1, item["end_day"] + 7)
    days = set(range(daily_until + 1))
    days.update(range(daily_until, n, 7))
    days.update(d for d in (0, item["end_day"], item.get("announce_day"), n - 1) if d is not None and 0 <= d < n)
    return sorted(days)


_ANIME_DB = ANIME_DB
_BY_BGM: dict | None = None
_BY_BGM_MTIME = None
_EXTRA_EMPTY = {
    "bgm_id": None, "name_cn": None, "name_jp": None, "start_date": None, "end_date": None,
    "s2_announce_date": None, "studio": None, "tags": None,
    "mal_score": None, "mal_members": None, "bgm_score": None, "bgm_votes": None,
    "source_type": None, "pixiv_illusts": None, "completed": False, "status": None,
}


def _parse_json_list(text):
    if not text:
        return None
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, list) and value else None


def _db_stamp(path):
    # V2 使用 WAL，提交时主文件时间可能不变。
    def stamp(file):
        try:
            return os.stat(file).st_mtime_ns
        except FileNotFoundError:
            return None
    return str(path), stamp(path), stamp(f"{path}-wal")


def _load_by_bgm() -> dict:
    global _BY_BGM, _BY_BGM_MTIME
    mtime = _db_stamp(_ANIME_DB)
    if _BY_BGM is not None and mtime == _BY_BGM_MTIME:
        return _BY_BGM
    loaded: dict = {}
    if os.path.exists(_ANIME_DB):
        import sqlite3
        from backend.lib import db as _db
        try:
            with _db.read_only(_ANIME_DB, rows=True) as con:
                from backend.db_v2.kizashi_queries import load_kizashi_inference_rows
                rows = load_kizashi_inference_rows(con)
                for row in rows:
                    if row["bgm_id"] is None:
                        continue
                    loaded[int(row["bgm_id"])] = {
                        "bgm_id": int(row["bgm_id"]),
                        "name_cn": row["name_cn"] or None,
                        "name_jp": row["name_jp"] or None,
                        "start_date": (row["start_date"] or "")[:10] or None,
                        "end_date": (row["end_date"] or "")[:10] or None,
                        "studio": row["studio"] or None,
                        "tags": _parse_json_list(row["tags"]),
                        "mal_score": row["mal_score"],
                        "mal_members": row["mal_members"],
                        "bgm_score": row["bgm_score"],
                        "bgm_votes": row["bgm_votes"],
                        "s2_announce_date": (row["s2_announce_date"] or "")[:10] or None,
                        "source_type": row["source_type"] or None,
                        "pixiv_illusts": row["pixiv_illusts"],
                        "completed": row["status"] == "completed",
                        "status": row["status"],
                    }
        except sqlite3.OperationalError as exc:
            print(f"[续作曲线] 读统一库失败，先只用模型里的名字：{exc}", flush=True)
            loaded = {}
    _BY_BGM_MTIME = mtime
    _BY_BGM = loaded
    return loaded


def _prefer(db_value, model_value):
    return db_value if db_value not in (None, "") else model_value


def _public_item(it: dict, extra: dict) -> dict:
    """概率来自模型；名字、日期、宣布日、制作、评分来自库。库里空着才退回模型原值。"""
    start = it["start_date"]
    year = it.get("year")
    if extra.get("start_date"):
        try:
            year = int(str(extra["start_date"])[:4])
        except ValueError:
            pass
    # 发布后保持日期和终态与该批次一致。
    announce = it.get("announce_date")
    announced = bool(it["announced"])
    return {
        "bgm_id": it["bgm_id"],
        "name_cn": _prefer(extra.get("name_cn"), it.get("name_cn")),
        "name_jp": _prefer(extra.get("name_jp"), it.get("name_jp")),
        "year": year,
        "start_date": start,
        "end_date": it["end_date"],
        "announced": announced,
        "announce_date": announce,
        "completed": it["completed"],   # 没宣布但已完结：不给概率
        "seq_status": extra.get("status"),   # sequel/announced/unannounced/completed/excluded
        "studio": extra.get("studio"),
        "tags": extra.get("tags"),
        "mal_score": extra.get("mal_score"),
        "mal_members": extra.get("mal_members"),
        "bgm_score": extra.get("bgm_score"),
        "bgm_votes": extra.get("bgm_votes"),
        "source_type": extra.get("source_type"),
        "pixiv_illusts": extra.get("pixiv_illusts"),  # 所属 IP 的 Pixiv 作品数（按 IP 日文名搜）
        "ban_status": (status := manual_lists.ban_status(it["bgm_id"])),
        "ban_label": ban_label(status),   # 页面文案，字在 config.BAN_LABEL_TAKEDOWN / BAN_LABEL_BLOCKED
    }


_LIST_FIELDS = ("bgm_id", "name_cn", "name_jp", "year", "start_date", "announced", "announce_date", "completed", "seq_status", "ban_status", "ban_label")


class CurveService:
    def __init__(self, model_path: str = MODEL_PATH) -> None:
        self.model_path = model_path
        self.mu = threading.Lock()
        self._check_lock = threading.Lock()
        self._extras = {}
        self.publication = None
        self.result: dict | None = None
        self.by_id: dict[int, int] = {}
        self.list_body: bytes = b""
        self.detail_body_cache: dict[int, bytes] = {}
        self.key = ""
        self.building = False
        self.error = ""
        self._stamp = None        # (库 mtime_ns, 今日, 模型文件)
        self._digest = ("", 0)    # (训练表指纹, 算指纹时的库 mtime_ns)
        self._failed_at = 0.0
        self._model_sha = ""
        self._model_stamp = None
        self._thread: threading.Thread | None = None

    # ---------- 后台 ----------
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="curve-watch", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while True:
            try:
                self.check()
            except Exception as exc:  # 不让线程死掉
                print(f"[续作曲线] 检查失败：{type(exc).__name__}: {exc}", flush=True)
            time.sleep(CHECK_SEC)

    def check(self, *, force=False):
        with self._check_lock:
            if force:
                self._stamp = None
            try:
                self._check(force)
            except Exception as exc:
                self._stamp = None
                with self.mu:
                    self.error = str(exc)
                raise
            if force and self.error:
                raise RuntimeError(self.error)
            return self.publication

    def _check(self, force):
        today = timeutil.today()
        db_mtime = _db_stamp(ANIME_DB)
        # 模型指纹：时间曲线 shape.pkl + 续作模型，换任一个都重算；文件变了才重读
        mstamp = tuple((os.stat(p).st_mtime_ns, os.stat(p).st_size) if os.path.isfile(p) else None
                       for p in (self.model_path, SEQ_PATH))
        stamp = (db_mtime, today.isoformat(), mstamp)
        if stamp == self._stamp and (not self.error or time.time() - self._failed_at < RETRY_SEC):
            return
        if not self._model_sha or mstamp != self._model_stamp:
            seq = _sha(SEQ_PATH)[:8] if os.path.isfile(SEQ_PATH) else "noseq"
            self._model_sha = f"{_sha(self.model_path)[:12]}{seq}"
            self._model_stamp = mstamp
        if self._digest[1] != db_mtime:
            self._digest = (rows_digest(), db_mtime)
        key = f"{self._digest[0]}_{today.isoformat()}_{self._model_sha}_{ENGINE_VERSION}"
        self._stamp = stamp
        if key == self.key and self.result is not None:
            self._publish(self.result, key, persist=force)   # 库改了名字/日期/宣布日：不重算曲线，只刷新列表
            return
        path = os.path.join(CACHE_DIR, f"curve_{key}.pkl")
        if os.path.isfile(path) and self._load(path, key):
            print(f"[续作曲线] 读缓存 {os.path.basename(path)}", flush=True)
            return
        self._build(today, key, path)

    def _build(self, today: datetime.date, key: str, path: str) -> None:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with self.mu:
            self.building = True
        print(f"[续作曲线] 开始计算（今日 {today}）", flush=True)
        t0 = time.time()
        cmd = [sys.executable, "-m", "kizashi.inference.build", "--today", today.isoformat(),
               "--model", self.model_path, "--out", path, "--key", key]
        try:
            proc = subprocess.run(cmd, cwd=FJSYS_DIR, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=BUILD_TIMEOUT_SEC)
            out = (proc.stdout + proc.stderr).strip()
            if proc.returncode != 0 or not os.path.isfile(path):
                raise RuntimeError(out[-800:] or f"退出码 {proc.returncode}")
            if out:
                print(out, flush=True)
            if not self._load(path, key):
                raise RuntimeError("缓存读不出来")
            print(f"[续作曲线] 计算完成，总用时 {time.time() - t0:.1f} 秒", flush=True)
            self._prune(path)
        except Exception as exc:
            with self.mu:
                self.error = f"{type(exc).__name__}: {exc}"
                self._failed_at = time.time()
            print(f"[续作曲线] 计算失败：{self.error}", flush=True)
        finally:
            with self.mu:
                self.building = False

    def _load(self, path: str, key: str) -> bool:
        try:
            with open(path, "rb") as fh:
                result = pickle.load(fh)
            if result.get("key") != key or result.get("engine") != ENGINE_VERSION:
                return False
        except Exception as exc:
            print(f"[续作曲线] 缓存 {os.path.basename(path)} 读取失败：{exc}", flush=True)
            return False
        self._publish(result, key)
        return True

    def _publish(self, result: dict, key: str, *, persist=True) -> None:
        """按库里最新的名字/日期/宣布日拼列表。库改了但曲线不用重算时也走这里刷新。"""
        by_bgm = _load_by_bgm()
        if len(result["items"]) != len(result["series"]):
            raise ValueError("不完整的曲线批次")
        items = []
        index = {}
        for i, (it, p) in enumerate(zip(result["items"], result["series"])):
            extra = by_bgm.get(int(it["bgm_id"]), dict(_EXTRA_EMPTY))
            row = _public_item(it, extra)
            if not row["bgm_id"] or row["bgm_id"] in index:
                continue
            brief = {k: row.get(k) for k in _LIST_FIELDS}
            if row["completed"]:
                brief.update(p_total=None, p_remain=None, spark=[])
            else:
                pr = None if row.get("announced") or it["p_remain"] is None else _r(it["p_remain"])
                brief.update(p_total=_r(it["p_total"]), p_remain=pr, spark=_spark(p))
            index[row["bgm_id"]] = i
            items.append(brief)
        body = json.dumps({"status": "ok", "today": result["today"], "computed_at": result.get("computed_at"),
                           "model": model_info(),
                           "count": len(items), "total": len(items), "items": items},
                          ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        with self.mu:
            if persist:
                from backend.heat_index.repository import HeatIndexRepository
                from backend.web.windows import sync_curve_snapshots
                self.publication = sync_curve_snapshots(HeatIndexRepository(db_path=ANIME_DB), result, key)
            self._extras = by_bgm
            self.result = result
            self.by_id = index
            self.list_body = body
            self.detail_body_cache = {}
            self.key = key
            self.error = ""

    def _prune(self, keep: str) -> None:
        files = sorted((os.path.join(CACHE_DIR, f) for f in os.listdir(CACHE_DIR)
                        if f.startswith("curve_") and f.endswith(".pkl")), key=os.path.getmtime, reverse=True)
        for old in files[KEEP_CACHES:]:
            if old != keep:
                try:
                    os.remove(old)
                except OSError:
                    pass

    # ---------- 接口 ----------
    def pending(self) -> dict | None:
        """还没有结果时接口要回的内容；有结果返回 None。"""
        with self.mu:
            if self.result is not None:
                return None
            if self.error and not self.building:
                return {"status": "error", "message": "续作曲线计算失败，稍后自动重试"}
        return {"status": "computing"}

    def list_payload(self) -> bytes:
        with self.mu:
            return self.list_body

    def detail_body(self, bgm_id: int) -> bytes | None:
        """详情 JSON。同一部番在曲线重算前只拼一次。"""
        bgm_id = int(bgm_id)
        with self.mu:
            generation = self.key
            hit = self.detail_body_cache.get(bgm_id)
        if hit is not None:
            return hit
        payload = self.detail_payload(bgm_id)
        if payload is None:
            return None
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        with self.mu:
            if self.key == generation and self.result is not None and bgm_id in self.by_id:
                self.detail_body_cache[bgm_id] = body
        return body

    def detail_payload(self, bgm_id: int) -> dict | None:
        with self.mu:
            result = self.result
            extras, generation = self._extras, self.key
            i = self.by_id.get(int(bgm_id)) if result is not None else None
        if i is None or result is None:
            return None
        it = result["items"][i]
        p = result["series"][i]
        days = _detail_days(it, len(p))
        extra = extras.get(int(it["bgm_id"]), dict(_EXTRA_EMPTY))
        out = _public_item(it, extra)
        # 模型的第几天按模型自己的开播日算；页面按库里的开播日标日期。两边差几天时整体平移，
        # 宣布日、完结日按库里的日期重算，免得圆环和曲线上的宣布日差一天。
        shift = _day_gap(it.get("start_date"), out.get("start_date")) or 0
        moved = lambda v: None if v is None else v + shift
        end_day = _day_gap(out.get("end_date"), out.get("start_date"))
        ann_day = _day_gap(out.get("announce_date"), out.get("start_date")) if out.get("announced") else None
        points = [(d + shift, _r(p[d])) for d in days if d + shift >= 0]
        out.update(today_day=moved(it.get("today_day")),
                   end_day=end_day if end_day is not None else moved(it.get("end_day")),
                   announce_day=(ann_day if ann_day is not None else moved(it.get("announce_day")))
                   if out.get("announced") else None,
                   rank=it.get("rank"))
        if not out["completed"] and not out["announced"]:
            out.update(it["forecast"])
        out.update(status="ok", as_of=result["today"], model_version=MODEL_NAME, generation_id=generation,
                   prediction_source=it["prediction_source"], today=result["today"], total=result.get("ranked", len(self.by_id)),
                   p_start=_r(it["p_start"]), p_total=it["p_total"],
                   p_remain=None if out["announced"] else it["p_remain"],
                   daily=len(days) == len(p),
                   series={"day": [d for d, _ in points], "p": [v for _, v in points]})
        if out.get("completed"):
            out.update(p_start=None, p_total=None, p_remain=None, rank=None, series={"day": [], "p": []})
        return out


def _day_gap(later, earlier) -> int | None:
    """两个日期（YYYY-MM-DD）差几天；缺一个或解析不了返回 None。"""
    try:
        return (datetime.date.fromisoformat(str(later)[:10]) - datetime.date.fromisoformat(str(earlier)[:10])).days
    except (TypeError, ValueError):
        return None


service = CurveService()
