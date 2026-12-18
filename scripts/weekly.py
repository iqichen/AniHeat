"""北京时间当季周榜。用 python -m scripts.weekly 运行。"""
import argparse
import asyncio
from datetime import date, timedelta

from backend.heat.batch import run_batch
from backend.heat.store import HeatStore
from backend.lib import common, timeutil


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只检查本季目标，不联网或写入")
    parser.add_argument("--force", action="store_true", help="最近 30 分钟内已有合格周榜也重新跑")
    parser.add_argument("--day", type=date.fromisoformat, help="按北京时间 YYYY-MM-DD 04:00 补跑，使用采集时的累计互动量")
    args = parser.parse_args(argv)
    now = timeutil.now()
    options = {}
    if args.day:
        cutoff = timeutil.day_start(args.day) + timedelta(hours=4)
        if cutoff > now:
            parser.error("不能提前发布未来的榜单")
        now = cutoff
        options["cutoff_ts"] = int(now.timestamp())
    year, month = common.infer_current_season(now)
    season = f"{year}-{month:02d}"
    targets = HeatStore().load_season_targets(season)
    if not targets:
        raise RuntimeError(f"{season} 没有可用番剧，保留原有榜单")
    print(f"北京时间 {now.isoformat()}，{season} 共 {len(targets)} 部", flush=True)
    if args.check:
        return 0
    since = now.date() if args.day else now - timedelta(minutes=30)
    result = asyncio.run(run_batch(seasons=[season], period="weekly",
                                   since=since, force=args.force or bool(args.day), **options))
    return int(bool(result["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
