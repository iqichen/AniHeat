"""排行调度（/api/rank、/api/cancel、/api/status）。

一次只跑一轮（B站限速共享）。再提交的排行进内存 FIFO 队列，前一轮结束（完成、失败或取消）
自动接着跑。同一季度、同样参数已经在跑或已在队列里则不重复入队，直接返回那一轮。
每轮真正开跑时才建 SeasonContext 和 RankRun，跑完就丢掉，不留全局季度状态；读接口不看这里。
队列不落盘，重启即清空。
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass

from backend.lib import bili
from backend.lib import common
from backend.lib import config
from backend.lib import monitor
from backend.rank import runner
from backend.rank.run_state import RankRun
from backend.rank.season import SeasonContext
from backend.server import boards
from backend.server.runtime import loop
from backend.server.response import WIND_DIALOG, Cooling, friendly_error


def _cooling_text(left: int) -> str:
    minutes, seconds = divmod(left, 60)
    return f"{minutes} 分 {seconds:02d} 秒后可再次生成"


def apply_form(items: list, rows: list[dict]) -> tuple[set[str], list[str]]:
    """勾选 → 本轮的番剧集合；常用名写进这一轮目录副本的 common_names（只作用于这一轮，不落盘）。

    常用名是别名列表，可被删空。搜索词是 IP 中文名加上这些别名，不用日文名。

    返回 (勾上的目录原名, 勾了但没对上目录的名字)。
    """
    by_title = boards.catalog_by_title(rows)
    included: set[str] = set()
    missed: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw = str(item.get("title") or "").strip()
        title = boards.resolve_submitted_title(raw, by_title)
        if not title:
            if item.get("compute") is True and raw:
                missed.append(raw)
            continue
        if item.get("compute") is True:
            included.add(title)
        if "commonName" in item:
            by_title[title]["common_names"] = common.clean_name_list(item.get("commonName") or "")
    return included, missed


def parse_char_picks(items, included_ids: set[int]) -> dict[tuple[int, int], tuple[bool, tuple[str, ...]]]:
    """角色页提交：{(bgm_id, char_id): (这一轮算不算, 别名)}。别名可被删空。不在勾选番里的忽略。"""
    if not isinstance(items, list):
        raise ValueError("没有角色列表")
    picks: dict[tuple[int, int], tuple[bool, tuple[str, ...]]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            bid = int(item.get("bgmId"))
            cid = int(item.get("charId"))
        except (TypeError, ValueError):
            continue
        if bid not in included_ids:  # 这里的集合是这一季的番，不要求番剧本身勾上
            continue
        picks[(bid, cid)] = (item.get("compute") is True, tuple(common.clean_name_list(item.get("aliases") or "")))
    return picks


def default_char_picks(rows: list[dict]) -> dict[tuple[int, int], tuple[bool, tuple[str, ...]]]:
    """没提交角色勾选时的默认：和网页角色页一样，这一季目录里每部番（勾没勾都算）能上榜的角色全部勾上，别名用库里的。"""
    picks: dict[tuple[int, int], tuple[bool, tuple[str, ...]]] = {}
    for row in boards.cast_payload(sorted(_season_ids(rows))):
        picks[(int(row["bgmId"]), int(row["charId"]))] = (True, tuple(common.clean_name_list(row["aliases"] or "")))
    return picks


def _season_ids(rows: list[dict]) -> set[int]:
    """这一季目录里的番。角色勾选和番剧勾选分开，取消勾选的番里的角色也认。"""
    ids: set[int] = set()
    for row in rows:
        bid = row.get("bangumi_id")
        if bid:
            ids.add(int(bid))
    return ids


def _signature(season: SeasonContext, included: set[str], rows: list[dict], picks: dict | None) -> tuple:
    """同一季度、勾选、常用名、角色勾选和角色别名都一样，就算同一轮。"""
    names = []
    for row in rows:
        title = common.row_title(row)
        if not title:
            continue
        names.append((title, tuple(row.get("common_names") or ())))
    char_part = None if picks is None else tuple(sorted(
        (bid, cid, on, aliases) for (bid, cid), (on, aliases) in picks.items()
    ))
    return (season.key, tuple(sorted(included)), tuple(sorted(names)), char_part)


@dataclass
class _Pending:
    job_id: str
    year: int
    month: int
    label: str
    rows: list
    included: set[str]
    common_names: object
    signature: tuple
    admin: bool = False           # 站长设备提交的：不守冷却
    char_picks: dict | None = None  # {(bgm_id, char_id): (勾选, 别名)}。网站提交没带 chars 时用 default_char_picks（全勾）


class RankJobs:
    def __init__(self) -> None:
        self.mu = threading.Lock()
        self._start_mu = threading.Lock()   # 两个 /api/rank 同时进来时串行校验、入队
        self.status = "idle"
        self.message = ""
        self.dialog = ""
        self.job_season = ""      # 最近一轮（在跑或刚结束）的季度名
        self.run: RankRun | None = None   # 正在跑的那一轮，跑完置空
        self.job = None           # concurrent Future，取消用
        self.last_start = 0.0     # 正在跑（或刚结束）那一轮的开跑时间：算用时、慢提醒用
        self.season_start: dict[str, float] = {}   # 每季上一轮开跑时间：冷却按季各算各的
        self.slow_alerted = 0.0   # 已经提醒过"算太久"的那一轮的开始时间
        self._current: _Pending | None = None
        self._queue: list[_Pending] = []

    # ---- 查询 ----
    def cooldown_left(self, label: str) -> int:
        """这一季距离下一轮可以开始还有几秒（每季独立）。调用方持有 self.mu。"""
        started = self.season_start.get(label)
        if not started:
            return 0
        return max(0, int(started + config.RANK_COOLDOWN_SEC - time.time() + 0.999))

    def _cooldowns_locked(self) -> dict[str, int]:
        out = {}
        for label in list(self.season_start):
            left = self.cooldown_left(label)
            if left > 0:
                out[label] = left
            else:
                self.season_start.pop(label, None)
        return out

    def _position_locked(self, pending: _Pending) -> int:
        """0 = 正在跑；1 起是等待队列里的顺序。调用方持有 self.mu。"""
        if self._current is pending:
            return 0
        return self._queue.index(pending) + 1

    def _receipt(self, pending: _Pending, duplicate: bool) -> dict:
        """调用方持有 self.mu。"""
        return {
            "ok": True,
            "jobId": pending.job_id,
            "position": self._position_locked(pending),
            "duplicate": duplicate,
        }

    def _mine_locked(self, job_id: str) -> dict | None:
        if not job_id:
            return None
        if self._current is not None and self._current.job_id == job_id:
            return {"jobId": job_id, "position": 0}
        for index, pending in enumerate(self._queue, start=1):
            if pending.job_id == job_id:
                return {"jobId": job_id, "position": index}
        return None

    def _find_locked(self, signature: tuple) -> _Pending | None:
        if self._current is not None and self._current.signature == signature:
            return self._current
        for pending in self._queue:
            if pending.signature == signature:
                return pending
        return None

    def status_payload(self, job_id: str = "", admin: bool = False) -> dict:
        """对外的状态。不暴露任何一轮的 jobId；带上自己的 job_id 时多给 mine。"""
        with self.mu:
            run = self.run
            running = self.status == "running" and run is not None
            snap = run.progress.snapshot() if running else {"fraction": 0.0, "label": ""}
            return {
                "status": self.status,
                "message": self.message,
                "dialog": self.dialog,
                "season": self.job_season,
                "hasPoster": boards.posters.has(self.job_season) if self.job_season else False,
                "cooldowns": {} if admin else self._cooldowns_locked(),   # {季度: 剩余秒}，只列还在冷却的季
                "progress": 0 if not running else int(round(min(0.99, snap["fraction"]) * 100)),
                "progressLabel": snap["label"] if running else "",
                "running": self._current is not None,
                "queue": [
                    {"season": pending.label, "position": index}
                    for index, pending in enumerate(self._queue, start=1)
                ],
                "mine": self._mine_locked(job_id),
            }

    # ---- 开始 / 取消 ----
    def start(self, body: dict, admin: bool = False) -> dict:
        label = str(body.get("season") or "").strip()
        season = SeasonContext.from_label(label)
        if season.year < config.RANK_OPEN_FROM_YEAR:
            raise ValueError("这一季暂未开放")
        with self._start_mu:
            picks = None
            items = body.get("items")
            if not isinstance(items, list):
                raise ValueError("没有番剧列表")
            rows = boards.load_rows(season)
            if not rows:
                raise ValueError("本季番剧尚未收录")
            # 改在副本上：常用名只作用于这一轮，目录不落盘
            rows = copy.deepcopy(rows)
            included, missed = apply_form(items, rows)
            if missed:
                raise ValueError("部分番剧无法匹配：" + "、".join(dict.fromkeys(missed)))
            common_names = common.attach_common_names(rows)
            # 带了 chars 就按每一行的勾选和别名。没带（脚本、维护重跑）就和网页默认一样：
            # 这一季库里所有能上榜的角色全部勾上、别名用库里的（default_char_picks）。
            raw_chars = body.get("chars", None)
            if raw_chars is None:
                picks = default_char_picks(rows)
            else:
                picks = parse_char_picks(raw_chars, _season_ids(rows))
            has_char = bool(picks) and any(on for on, _aliases in picks.values())
            if not included and not has_char:
                raise ValueError("请至少勾选一部番剧或一个角色")
            signature = _signature(season, included, rows, picks)
            with self.mu:
                found = self._find_locked(signature)
                if found is not None:
                    return self._receipt(found, duplicate=True)
                # 每季独立冷却：这一季上一轮开跑不到 30 分钟就拒绝；别的季在跑时照样排队
                left = 0 if admin else self.cooldown_left(season.label)   # 站长设备不受冷却
                if left > 0:
                    raise Cooling(_cooling_text(left))
                pending = _Pending(
                    job_id=secrets.token_urlsafe(8),   # 随机不可猜：取消只认这个 id
                    year=season.year,
                    month=season.month,
                    label=season.label,
                    rows=rows,
                    included=included,
                    common_names=common_names,
                    signature=signature,
                    admin=admin,
                    char_picks=picks,
                )
                if self._current is None:
                    self._arm(pending)
                else:
                    self._queue.append(pending)
                return self._receipt(pending, duplicate=False)

    def _arm(self, pending: _Pending) -> None:
        """把这一轮标成正在跑并丢进事件循环。调用方持有 self.mu。"""
        self._current = pending
        self.status = "running"
        self.message = ""
        self.dialog = ""
        self.job_season = pending.label
        self.run = None
        self.job = asyncio.run_coroutine_threadsafe(self._rank(pending), loop)

    def cancel(self, job_id: str) -> dict:
        """只取消 job_id 这一轮：在队列里就移出队列，正在跑就取消；已经结束或不存在则什么都不动。"""
        with self.mu:
            dequeued = next((p for p in self._queue if p.job_id == job_id), None)
            if dequeued is not None:
                self._queue.remove(dequeued)
            elif self._current is None or self._current.job_id != job_id:
                return {"ok": False, "message": "这一轮已经结束或不存在"}
            else:
                job = self.job
                if self.status != "running" or job is None:
                    return {"ok": False, "message": "现在没有在计算"}
        if dequeued is not None:
            monitor.record_event("rank_dequeued", f"取消了排队中的一轮（{dequeued.label}）", season=dequeued.label)
            return {"ok": True, "jobId": job_id, "was": "queued"}
        job.cancel()
        return {"ok": True, "jobId": job_id, "was": "running"}

    # ---- 一轮 ----
    def _complete(self, status: str, message: str = "", dialog: str = "") -> int | None:
        """本轮收尾。后面还有排队的就立刻接着跑，不把失败或取消留给下一轮。"""
        with self.mu:
            took = int(time.time() - self.last_start) if self.last_start else None
            self.job = None
            self.run = None
            nxt = self._queue.pop(0) if self._queue else None
            if nxt is None:
                self._current = None
                self.status = status
                self.message = message
                self.dialog = dialog
            else:
                self._arm(nxt)
            return took

    async def _wait_cooldown(self, label: str) -> None:
        """队列里接上来的一轮，也守本季「从上一轮开跑算起」的最短间隔。"""
        while True:
            with self.mu:
                left = self.cooldown_left(label)
            if left <= 0:
                return
            await asyncio.sleep(left)

    def _open_run(self, pending: _Pending) -> RankRun:
        run = RankRun(
            season=SeasonContext.of(pending.year, pending.month),
            rows=pending.rows,
            included=pending.included,
            common_names=pending.common_names,
            char_picks=pending.char_picks,
        )
        run.job_id = pending.job_id   # 榜没满、没覆盖公共榜时结果按 jobId 另存，只给提交的人看
        with self.mu:
            self.run = run
            self.last_start = time.time()
            if not _maint_consume(pending.label):   # 维护重跑（data/maint_no_cooldown.json 里列的季）不计冷却
                self.season_start[pending.label] = self.last_start
        return run

    async def _rank(self, pending: _Pending) -> None:
        label = pending.label
        token = bili._abort_on_empty.set(True)
        try:
            if not pending.admin:
                await self._wait_cooldown(label)
            run = self._open_run(pending)
            await runner.run_ranking(run)
            boards.publish(run.season)
            took = self._complete("done")
            monitor.record_event("rank_done", f"生成榜单完成（{label}），用时 {took} 秒", season=label, seconds=took)
        except asyncio.CancelledError:
            # 网页上点了取消。热度缓存只在整轮跑完才写，所以旧榜单不受影响。
            took = self._complete("idle", message="已取消这一轮")
            monitor.record_event("rank_cancelled", f"取消了这一轮（{label}），已算 {took} 秒", season=label, seconds=took)
        except Exception as exc:
            self._fail(exc, label)
        finally:
            bili._abort_on_empty.reset(token)

    def _fail(self, exc: BaseException, label: str) -> None:
        text = str(exc)
        empty = isinstance(exc, bili.EmptyPacketAbort)
        blocked = "BILI_API_BLOCKED" in text
        wind = empty or blocked
        took = self._complete("error", dialog=WIND_DIALOG if wind else friendly_error(text))
        if empty:
            kind, why = "rank_empty", "B站返回空包"
        elif blocked:
            kind, why = "rank_blocked", "B站风控"
        else:
            kind, why = "rank_error", friendly_error(text).splitlines()[0]
        monitor.report(kind, f"生成榜单失败（{label}）：{why}"[:300], exc, season=label, seconds=took)

    # ---- 后台 ----
    def watch_thread(self) -> None:
        """一轮算超过 RANK_SLOW_ALERT_SEC 还没完就提醒，每轮一次。"""
        while True:
            time.sleep(60)
            with self.mu:
                started = self.last_start
                # run 为空是两轮之间的冷却空档，不算这一轮已经跑了那么久
                slow = (self.status == "running" and self.run is not None and started
                        and self.slow_alerted != started
                        and time.time() - started >= config.RANK_SLOW_ALERT_SEC)
                if slow:
                    self.slow_alerted = started
                label = self.job_season
            if slow:
                minutes = int((time.time() - started) // 60)
                monitor.report("rank_slow", f"这一轮（{label}）已经算了 {minutes} 分钟还没完", season=label)


jobs = RankJobs()


MAINT_NO_COOLDOWN = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "maint_no_cooldown.json")


def _maint_consume(label: str) -> bool:
    """data/maint_no_cooldown.json 是季度名列表（如 ["2016年1月"]）。
    列着的季这一轮开跑不记冷却，用掉一次就从文件里删掉。网页改不了这个文件。"""
    try:
        with open(MAINT_NO_COOLDOWN, encoding="utf-8") as f:
            labels = json.load(f)
    except (OSError, ValueError):
        return False
    if not isinstance(labels, list) or label not in labels:
        return False
    labels.remove(label)
    tmp = MAINT_NO_COOLDOWN + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(labels, f, ensure_ascii=False)
    os.replace(tmp, MAINT_NO_COOLDOWN)
    print(f"[维护] {label} 维护重跑，不计冷却", flush=True)
    return True
