"""按季度串行运行热度任务，仅发布通过质量检查的结果。"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from datetime import date, datetime
import json
import os
from pathlib import Path
import re
import time

from backend.lib import timeutil
from .engine import HeatEngine, SearchUnavailable
from .scoring import ALGORITHM_VERSION as HEAT_ALGO
from .store import HeatStore


def _quarters(start, end, seasons):
    def index(value):
        if not value or not re.fullmatch(r"\d{4}-(01|04|07|10)", value):
            raise ValueError("季度须为 YYYY-01、YYYY-04、YYYY-07 或 YYYY-10")
        return int(value[:4]) * 4 + int(value[-2:]) // 3

    if seasons:
        if isinstance(seasons, str):
            seasons = [seasons]
        keys = list(dict.fromkeys(s for item in seasons for s in item.split(",")))
        for key in keys:
            index(key)
        return keys
    first, last = index(start), index(end)
    if first > last:
        raise ValueError("--from 必须早于或等于 --to")
    return [f"{i // 4:04d}-{i % 4 * 3 + 1:02d}" for i in range(first, last + 1)]


def _search_stages(stats):
    return (stats.get("outcomes"), stats.get("character_outcomes", {}),
            stats.get("short_outcomes", {}), stats.get("stage_outcomes", {}))


def _packet_count(stats):
    """只累计可信的空包数。损坏的统计由质量检查拦截，不应打断后续季度。"""
    count = 0
    for stage in _search_stages(stats):
        value = stage.get("packet") if isinstance(stage, dict) else None
        if type(value) is int and value > 0:
            count += value
    return count


def _healthy(stats, max_pkt):
    if not isinstance(stats, dict):
        return False
    for outcomes in _search_stages(stats):
        if not isinstance(outcomes, dict):
            return False
        errors = [outcomes.get(key, 0) for key in ("packet", "error", "banned")]
        if any(type(n) is not int or n < 0 for n in errors) or sum(errors) > max_pkt:
            return False
    missing = stats.get("missing_first_pages", 0)
    merged = stats.get("merged_videos")
    return (type(missing) is int and 0 <= missing <= max_pkt
            and all(type(n) is int and n > 0 for n in (merged, stats.get("videos", merged))))


def _fresh(created, since):
    if since is None:
        return True
    if isinstance(created, (int, float)) or str(created).isdigit():
        stamp = timeutil.from_ts(float(created))
    else:
        stamp = timeutil.parse(str(created))
    if stamp is None:
        return False
    if isinstance(since, datetime):
        return timeutil.to_bj(since) <= stamp <= timeutil.now()
    return stamp.date() >= since


def _eligible(db, row, period, since, max_pkt):
    # 兼容只有统计摘要的记录。V2 库须与网站的可见性和发布时三榜检查一致。
    if "status" in row.keys() and row["status"] == "draft":
        return False
    try:
        if not _fresh(row["created_at"], since):
            return False
        stats = json.loads(row["stats_json"])
    except (ValueError, TypeError, OverflowError, OSError):
        return False
    if not _healthy(stats, max_pkt):
        return False
    if period == "weekly" and "run_id" in row.keys():
        count = db.execute("""
            SELECT count(DISTINCT entity_type) FROM ranking_entry WHERE run_id=?
            AND (entity_type='anime' OR (entity_type IN ('char_m','char_f') AND score>0))
        """, (row["run_id"],)).fetchone()[0]
        return count == 3
    return True


def _completed(db_path, period, since, max_pkt):
    path = Path(db_path)
    if not path.exists():
        return set()
    from backend.db_v2.v2_schema import open_v2
    with open_v2(path, readonly=True) as db:

        if not db.execute("PRAGMA table_info(ranking_run)").fetchone():
            return set()
        rows = db.execute(
            "SELECT * FROM ranking_run WHERE is_current=1 AND period_type=? AND algorithm_version=?",
            (period, HEAT_ALGO))
        return {row["season"] for row in rows if _eligible(db, row, period, since, max_pkt)}


class _AlreadyPublished(Exception):
    """搜索期间另一任务已发布合格周榜。"""


class _GuardedStore(HeatStore):
    """引擎在返回前发布，必须在此处拦截，同时保留角色榜参数。"""

    def __init__(self, max_pkt):
        super().__init__()
        self.max_pkt = max_pkt
        self.recheck_weekly = False
        self.since = None

    def _current_for_publish(self, con, result):
        current = super()._current_for_publish(con, result)
        if (self.recheck_weekly and result.period_type == "weekly" and current
                and current["algorithm_version"] == HEAT_ALGO
                and _eligible(con, current, "weekly", self.since, self.max_pkt)):
            raise _AlreadyPublished(_packet_count(result.stats))
        return current

    def publish_board(self, result, **kwargs):
        if not _healthy(result.stats, self.max_pkt):
            return None
        if getattr(result, "period_type", None) == "weekly":
            # HeatStore 仅写入正分角色，非空列表也可能在入库时变为空榜。
            if not result.entries or not all(
                any(e.score > 0 for e in kwargs.get(group) or ()) for group in ("males", "females")
            ):
                raise SearchUnavailable("周榜缺少番剧或角色数据，保留原榜")
        return super().publish_board(result, **kwargs)


@contextmanager
def _network(local_pool):
    if not local_pool:
        yield
        return
    from proxy.local_pool import LocalProxyPool
    previous = os.environ.get("ANIHEAT_BILI_DIRECT")
    os.environ["ANIHEAT_BILI_DIRECT"] = "0"
    try:
        with LocalProxyPool():
            yield
    finally:
        if previous is None:
            del os.environ["ANIHEAT_BILI_DIRECT"]
        else:
            os.environ["ANIHEAT_BILI_DIRECT"] = previous


async def run_batch(start=None, end=None, *, seasons=None, period="seasonal", concurrency=24,
                    max_pkt=10, retries=2, since=None, force=False, local_pool=False, cutoff_ts=None):
    """显式 seasons 优先于起止季度。未指定 since 时接受任意日期的健康记录。"""
    if period not in ("seasonal", "weekly") or concurrency < 1 or min(max_pkt, retries) < 0:
        raise ValueError("请检查周期、并发、空包阈值和重试次数")
    if isinstance(since, str):
        since = date.fromisoformat(since)
    keys = _quarters(start, end, seasons)
    started = time.monotonic()
    store = _GuardedStore(max_pkt)
    store.recheck_weekly = period == "weekly" and not force
    store.since = since
    done = set() if force else _completed(store.db_path, period, since, max_pkt)
    success, skipped, failed = [], [], []
    speed, streak, packets = concurrency, 0, 0
    with _network(local_pool and bool(set(keys) - done)):
        engine = None
        try:
            for i, season in enumerate(keys, 1):
                prefix = f"[{i}/{len(keys)}] {season}"
                if season in done:
                    skipped.append(season)
                    reason = "已有合格榜单"
                    if isinstance(since, datetime):
                        reason = f"北京时间 {timeutil.iso(since)} 起已有合格榜单"
                    print(prefix, f"跳过，{reason}", flush=True)
                    continue
                if engine is None:
                    engine = HeatEngine(store=store, concurrency=speed)
                for attempt in range(retries + 1):
                    engine.concurrency = speed
                    print(prefix, f"第 {attempt+1} 次，并发 {speed}", flush=True)
                    try:
                        options = {} if cutoff_ts is None else {"cutoff_ts": cutoff_ts}
                        result = await engine.run_season(season, period_type=period, **options)
                    except _AlreadyPublished as exc:
                        packets += exc.args[0]
                        skipped.append(season)
                        print(prefix, "跳过，搜索期间已有合格周榜发布", flush=True)
                        break
                    except SearchUnavailable as exc:
                        # 无首屏时引擎只在异常消息中附带 outcomes。
                        match = re.search(r"""['"]packet['"]:\s*(\d+)""", str(exc))
                        packets += int(match[1]) if match else 0
                        reason = str(exc)
                    except Exception as exc:
                        streak = 0
                        failed.append(season)
                        print(prefix, "失败", type(exc).__name__, str(exc), flush=True)
                        break
                    else:
                        stats = result.stats if isinstance(result.stats, dict) else {}
                        health = stats.get("search_health")
                        if health:
                            print(prefix, f"搜索 {health['pages']} 页，补请求 {health['retries']}，"
                                  f"恢复 {health['recovered']} 页，失败 {health['failures']}，"
                                  f"缺首屏作品 {stats['missing_first_pages']}", flush=True)
                        pkt = _packet_count(stats)
                        packets += pkt
                        reason = f"pkt={pkt}，视频={stats.get('merged_videos', 0)}"
                        if _healthy(stats, max_pkt):
                            success.append(season)
                            print(prefix, "成功", reason, flush=True)
                            streak += 1
                            if streak >= 2:
                                speed = min(concurrency, speed + max(1, concurrency // 4))
                                streak = 0
                            break
                    streak = 0
                    speed = min(speed, max(4, speed // 2))
                    if attempt == retries:
                        failed.append(season)
                        print(prefix, "失败，未发布", reason, flush=True)
                        break
                    delay = min(30, 2 ** (attempt + 1))
                    print(prefix, reason, f"未发布，{delay}s 后以并发 {speed} 重试", flush=True)
                    await asyncio.sleep(delay)
        finally:
            if engine is not None:
                await engine.close()
    elapsed = time.monotonic() - started
    for label, items in (("成功", success), ("跳过", skipped), ("失败", failed)):
        print(f"{label} {len(items)} 季", " ".join(items) or "-")
    print(f"总耗时 {elapsed:.1f}s，总空包 {packets}（含重试）")
    return dict(success=success, skipped=skipped, failed=failed, packets=packets, elapsed=elapsed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="start")
    parser.add_argument("--to", dest="end")
    parser.add_argument("--seasons", nargs="+", help="空格或逗号分隔，优先于起止季度")
    parser.add_argument("--period", choices=("seasonal", "weekly"), default="seasonal")
    parser.add_argument("--concurrency", type=int, default=24)
    parser.add_argument("--max-pkt", type=int, default=10)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--since", type=date.fromisoformat)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--local-pool", action="store_true")
    args = parser.parse_args()
    try:
        summary = asyncio.run(run_batch(**vars(args)))
    except ValueError as exc:
        parser.error(str(exc))
    return int(bool(summary["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
