"""按 IP 批量计算 V2 热度，逐条写入 ip_metric_snapshot，重跑时跳过新鲜快照。"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    sys.path.insert(0, str(ROOT))

from backend.heat import BiliSearchClient, HeatEngine, HeatStore
from backend.heat.engine import SearchUnavailable
from backend.lib import timeutil
from backend.lib.db import ANIME_DB


async def run(args) -> int:
    store = HeatStore(db_path=ANIME_DB)
    ids = {s.strip() for s in args.ids.split(",") if s.strip()} if args.ids else None
    ips = store.pending_ips(0 if args.force else args.fresh_days, ids)
    if args.limit:
        ips = ips[:args.limit]
    queue = iter(ips)
    progress = dict(total=len(ips), done=0, zero=[], failed=[], started=time.time())
    args.progress.parent.mkdir(parents=True, exist_ok=True)

    def report(status):
        done = progress["done"]
        elapsed = time.time() - progress["started"]
        progress.update(status=status, updated=timeutil.iso(),
                        eta_min=round((len(ips) - done) * elapsed / done / 60, 1) if done else None)
        args.progress.write_text(json.dumps(progress, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{status} {done}/{len(ips)}，零热度 {len(progress['zero'])}，失败 {len(progress['failed'])}", flush=True)

    consecutive_errors = 0
    stopped = False

    async def worker():
        nonlocal consecutive_errors, stopped
        for ip in queue:
            if stopped:
                return
            try:
                result = await engine.compute_ip_heat(ip, save=True)
                consecutive_errors = 0
                if not result["heat"]:
                    progress["zero"].append({"ip_id": ip})
            except Exception as exc:
                consecutive_errors = consecutive_errors + 1 if isinstance(exc, SearchUnavailable) else 0
                if consecutive_errors >= 5:
                    stopped = True
                progress["failed"].append({"ip_id": ip, "why": str(exc)[:300]})
                print(f"{ip} 失败 {exc}", file=sys.stderr, flush=True)
            progress["done"] += 1
            if progress["done"] % 10 == 0:
                report("running")
            if not stopped and args.gap and args.workers == 1 and progress["done"] < len(ips):
                await asyncio.sleep(args.gap)

    report("running")
    async with BiliSearchClient() as client:
        engine = HeatEngine(store=store, client=client)
        async with asyncio.TaskGroup() as group:
            for _ in range(min(args.workers, len(ips))):
                group.create_task(worker())
    if stopped:
        report("blocked_stop")
        return 3
    report("done")
    return int(bool(progress["failed"]))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ids", default="", help="逗号分隔的 IP 编号")
    parser.add_argument("--fresh-days", type=int, default=30, help="跳过最近 N 天内已计算的 IP")
    parser.add_argument("--force", action="store_true", help="忽略已有快照")
    parser.add_argument("--limit", type=int, default=0, help="最多计算的 IP 数，0 为不限")
    parser.add_argument("--workers", type=int, default=1, help="并发 IP 数")
    parser.add_argument("--gap", type=float, default=0.6, help="单并发时相邻 IP 间隔秒数")
    parser.add_argument("--progress", type=Path, default=ROOT / "cache/logs/refresh_ip_heat_progress.json")
    args = parser.parse_args()
    if args.workers < 1 or not math.isfinite(args.gap) or min(args.limit, args.fresh_days, args.gap) < 0:
        parser.error("workers 必须为正数，limit、fresh-days 和 gap 不能为负数")
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
