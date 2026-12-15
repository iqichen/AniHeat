"""refresh_entries / add_entries 共用：Bangumi 拉取（带磁盘缓存、限速）、字段解析、写库前备份。

缓存目录 cache/bgm_api/（按接口分 subject / persons / related），--refetch 时强制重拉。
"""
from __future__ import annotations

import json
import re
import os
import sqlite3
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend.db_v2.v2_schema import open_v2  # noqa: E402
from backend.lib.db import ANIME_DB  # noqa: E402
from backend.lib import timeutil  # noqa: E402

API = "https://api.bgm.tv/v0"
UA = "fjsys-animedb/1.0 (personal anime library; non-commercial)"
CACHE = ROOT / "cache" / "bgm_api"
BACKUP_DIR = ROOT / "data" / "backups"


TYPE_MAP = {"TV": "TV", "WEB": "网络", "剧场版": "剧场版", "Movie": "剧场版"}


class Bgm:
    def __init__(self, gap: float = 1.0, refetch: bool = False):
        self.gap, self.refetch = gap, refetch
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept": "application/json"})
        tok = os.environ.get("BGM_TOKEN")
        if tok:
            self.s.headers["Authorization"] = f"Bearer {tok}"
        self._last = 0.0
        self.net = self.hit = 0

    def get(self, kind: str, bgm_id: int, url: str):
        path = CACHE / kind / f"{bgm_id}.json"
        if path.exists() and not self.refetch:
            self.hit += 1
            return json.loads(path.read_text(encoding="utf-8"))
        path.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(4):
            wait = self.gap - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            self.net += 1
            try:
                r = self.s.get(url, timeout=30)
            except requests.RequestException:
                time.sleep(2 * (attempt + 1))
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(3 * (attempt + 1))
                continue
            if r.status_code == 404:
                return None
            r.raise_for_status()
            data = r.json()
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return data
        raise RuntimeError(f"Bangumi 请求失败：{url}")

    def subject(self, i: int):
        return self.get("subject", i, f"{API}/subjects/{i}")

    def persons(self, i: int):
        return self.get("persons", i, f"{API}/subjects/{i}/persons") or []

    def characters(self, i: int):
        return self.get("characters", i, f"{API}/subjects/{i}/characters") or []

    def related(self, i: int):
        return self.get("related", i, f"{API}/subjects/{i}/subjects") or []


def _info(subject: dict, *keys):
    for row in subject.get("infobox") or []:
        if row.get("key") in keys:
            v = row.get("value")
            if isinstance(v, list):
                v = "、".join(x.get("v", "") if isinstance(x, dict) else str(x) for x in v)
            return (v or "").strip() or None
    return None


def _date(s):
    if not s:
        return None
    s = str(s).strip().replace("年", "-").replace("月", "-").replace("日", "")
    parts = [p for p in s.split("-") if p.strip().isdigit()]
    if len(parts) == 3:
        return f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
    return None


_NOISE = {"TV", "WEB", "剧场版", "OVA", "日本", "日本动画", "动画", "TVA", "原创", "续作", "已完结", "连载中"}


def _noise_tag(t: str) -> bool:
    """去掉年份/季度/平台/「xx改」这类泛标签。"""
    import re
    return t in _NOISE or bool(re.fullmatch(r"\d{4}(年)?(\d{1,2}月)?|\d{4}年?[春夏秋冬]", t)) or t.endswith("改")


def _eps(subject):
    """集数：优先 infobox「话数」（不含 SP），否则 Bangumi eps。"""
    v = _info(subject, "话数")
    m = re.match(r"\s*(\d+)", str(v or ""))
    if m:
        return int(m.group(1))
    return subject.get("eps") or subject.get("total_episodes") or None


def parse(subject: dict, persons: list) -> dict:
    """Bangumi subject → anime 表字段（只给能从 Bangumi 拿到的）。"""
    rating = subject.get("rating") or {}
    studio = _info(subject, "动画制作", "アニメーション制作")
    for p in persons:
        rel = p.get("relation")
        if not studio and rel == "动画制作":
            studio = p.get("name")
    tags = [t["name"] for t in sorted(subject.get("tags") or [], key=lambda t: -t.get("count", 0))
            if not _noise_tag(t["name"])][:8]
    return {
        "name_jp": subject.get("name") or None,
        "name_cn": subject.get("name_cn") or None,
        "type": TYPE_MAP.get(subject.get("platform") or "", subject.get("platform") or None),
        "start_date": _date(subject.get("date")) or _date(_info(subject, "放送开始", "上映年度", "上映日")),
        "end_date": _date(_info(subject, "播放结束", "放送结束")),
        "episodes": _eps(subject),
        "studio": studio,
        "tags": json.dumps(tags, ensure_ascii=False) if tags else None,
        "bgm_score": rating.get("score") or None,
        "bgm_votes": rating.get("total") or None,
    }


def season_of(start_date):
    """开播日 → '2026-10'（1-3→01, 4-6→04 …）。"""
    if not start_date:
        return None
    y, m = int(start_date[:4]), int(start_date[5:7])
    return f"{y}-{(m - 1) // 3 * 3 + 1:02d}"


def now_iso():
    return timeutil.iso()


def connect():
    con = sqlite3.connect(ANIME_DB)
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=5000")
    con.row_factory = sqlite3.Row
    return con


KEEP_DB_BACKUPS = 5   # data/backups/ 顶层 anime_*.db 只留最新这么多份


def backup(tag: str) -> Path:
    """写库前备份 anime.db 到 data/backups/anime_<tag>_<时间>.db，并只留最新 KEEP_DB_BACKUPS 份。
    一次操作只备份一次：每个命令本身整批改完只调一次；连着跑多条命令（比如逐个 chars add）时，
    先设同一个 FJ_BACKUP_BATCH（如 export FJ_BACKUP_BATCH=$(date +%s)），这一批只在第一条命令前备份，后面的直接复用。"""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    batch = re.sub(r"[^\w-]", "_", os.environ.get("FJ_BACKUP_BATCH", "").strip())
    marker = BACKUP_DIR / f".batch_{batch}" if batch else None
    if marker is not None and marker.exists():
        prev = Path(marker.read_text(encoding="utf-8").strip())
        if prev.exists():
            return prev   # 本批已备份过
    dst = BACKUP_DIR / f"anime_{tag}_{timeutil.stamp()}.db"
    n = 2
    while dst.exists():   # 同一秒连续两次写库，别覆盖前一份
        dst = BACKUP_DIR / f"anime_{tag}_{timeutil.stamp()}_{n}.db"
        n += 1
    with open_v2(ANIME_DB, readonly=True) as src, open_v2(dst) as out:
        src.backup(out)
    if marker is not None:
        marker.write_text(str(dst), encoding="utf-8")
    olds = sorted(BACKUP_DIR.glob("anime_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in olds[KEEP_DB_BACKUPS:]:
        p.unlink()
    for m in BACKUP_DIR.glob(".batch_*"):   # 一天前的批次标记没用了
        if m != marker and time.time() - m.stat().st_mtime > 86400:
            m.unlink()
    return dst


def log_changes(tag: str, lines: list[str]) -> Path:
    d = ROOT / "cache" / "logs"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"animedb_{tag}_{timeutil.stamp()}.log"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p
