"""维护脚本共用：按网站同一套流程跑一季（番剧 + 角色），不写网站榜单、不写库。"""
from __future__ import annotations

import asyncio

from backend.animedb.catalog_sync import rows_for_season
from backend.lib import common
from backend.lib.common import global_clean
from backend.rank import runner
from backend.rank.run_state import RankRun
from backend.rank.scoring import adjusted_video_heat
from backend.rank.season import SeasonContext
from backend.server import boards
from backend.server.jobs import apply_form

def run_season(label: str, scope: str = "all") -> RankRun:
    """跑一季：按网站的默认勾选。时间窗和网站同一套（bili.anime_search_window）。热度报告写到 cache/reports/。"""
    season = SeasonContext.from_label(label)
    rows = rows_for_season(season.key)
    items = [{"title": r["title"], "compute": r["compute"]} for r in boards.catalog_rows(rows, current=not season.history)]
    included, _ = apply_form(items, rows)
    run = RankRun(season=season, rows=rows, included=included, common_names=common.attach_common_names(rows),
                  save_board=False, scope=scope, deep_count=25)
    asyncio.run(runner.run_ranking(run))
    return run


def videos_of(vid_dict) -> list[dict]:
    """vid_dict / weighted_videos 两种写法都拆成视频列表。"""
    vals = vid_dict.values() if isinstance(vid_dict, dict) else vid_dict
    return [v[0] if isinstance(v, tuple) else v for v in vals]


def video_text(v: dict) -> str:
    return global_clean(f"{v.get('title', '')} {v.get('tag', '')}")


def alias_shares(videos: list[dict], names: list[str]) -> dict[str, float]:
    """每个名字命中的视频热度占比（标题 + tag 里出现就算命中；一条视频可算给几个名字）。"""
    total = sum(adjusted_video_heat(v) for v in videos) or 1.0
    out: dict[str, float] = {}
    for name in names:
        key = global_clean(name)
        if key:
            out[name] = sum(adjusted_video_heat(v) for v in videos if key in video_text(v)) / total
    return out
