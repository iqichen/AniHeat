"""已有 deep_heat JSON 补套用搜索词屏蔽番占榜尾（backend/rank/banned_slots.py）。

勾上但没进精排的先补进名单（热度 0），再排到榜尾。默认勾选和网站同一套。

python -m maint.apply_banned_slots 2017-01 2026-07 [--apply]
python -m maint.apply_banned_slots all [--apply]     # cache/heat 下全部季度
不加 --apply 只打印前后的番剧榜前 15。写之前备份到 cache/heat/backup/。--keep-time 不改 time（默认改成现在，让海报重画）。
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import sys

from backend.animedb.catalog_sync import rows_for_season
from backend.lib import config, timeutil
from backend.rank import banned_slots
from backend.rank.season import SeasonContext
from backend.server import boards

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HEAT = os.path.join(ROOT, "cache", "heat")


def _path(season_key: str) -> str:
    y, m = season_key.split("-")
    return os.path.join(HEAT, f"deep_heat_{y}_{m}.json")


def _fill_checked_blocked(rec: dict, season_key: str) -> None:
    """勾上的搜索词屏蔽番不在这份榜里就补热度 0。默认勾选和网站同一套。"""
    year, month = (int(part) for part in season_key.split("-"))
    blocked = banned_slots.blocked_ids()
    present = {int(row[2]) for row in rec.get("animes") or [] if len(row) > 2 and row[2] is not None}
    current = not SeasonContext.of(year, month).history
    for row in boards.catalog_rows(rows_for_season((year, month)), current=current):
        bid = row.get("bgmId")
        if row.get("compute") and bid and int(bid) in blocked and int(bid) not in present:
            rec.setdefault("animes", []).append([row["title"], 0, int(bid)])
            present.add(int(bid))


def main(argv: list[str]) -> int:
    apply = "--apply" in argv
    keep_time = "--keep-time" in argv
    seasons = [a for a in argv if not a.startswith("--")]
    if seasons == ["all"]:
        seasons = sorted(re.sub(r"deep_heat_(\d{4})_(\d{2})\.json", r"\1-\2", os.path.basename(p))
                         for p in glob.glob(os.path.join(HEAT, "deep_heat_*.json")))
    n = config.DASHBOARD_RANK_COUNT
    for s in seasons:
        path = _path(s)
        if not os.path.exists(path):
            print(f"{s} 没有 {path}")
            continue
        with open(path, encoding="utf-8") as fh:
            rec = json.load(fh)
        before = [r[0] for r in rec.get("animes", [])][:n]
        _fill_checked_blocked(rec, s)
        banned_slots.apply(rec)
        after = [r[0] for r in rec.get("animes", [])][:n]
        if before == after:
            continue
        out = [x for x in before if x not in after]
        ins = [x for x in after if x not in before]
        print(f"{s} 搜索词屏蔽 {len(rec.get('banned_slots') or [])} 部  挤出 {'、'.join(out) or '-'}  进 {'、'.join(ins) or '-'}")
        if not apply:
            continue
        bdir = os.path.join(HEAT, "backup")
        os.makedirs(bdir, exist_ok=True)
        shutil.copy2(path, os.path.join(bdir, f"{os.path.basename(path)}.{timeutil.stamp()}"))
        if not keep_time:
            rec["time"] = timeutil.now().isoformat(timespec="seconds")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(rec, fh, ensure_ascii=False)
        os.replace(tmp, path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
