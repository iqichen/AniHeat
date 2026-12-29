"""首屏只读榜单与最新预测快照，不触发推理。"""
from typing import Literal

from fastapi import APIRouter

from backend.lib.manual_lists import bans
from ..cover_store import localize
from ..shared import fail, published_board, record, repo, season_key
from .anime import forecast_context
from .heat import decorate

router = APIRouter(prefix="/api/aura")
_KINDS = ("anime", "male", "female")
_SHARED = ("bgm_id", "ip_id", "rank", "rank_delta", "score", "score_change_pct",
           "season_pct", "historyPct", "video_count", "up_count", "flags")
_FORECAST = ("prediction_source", "generation_id", "status", "p_total", "p_remain", "p_next_30", "p_next_90",
             "window_prob", "window_start", "window_end", "announced", "announce_date")


def _summary(row, kind, blocked):
    item = {key: row[key] for key in _SHARED}
    item.update(anime_id=row["anime_id"], cover_url=row["cover_url"], name_cn=row["name_cn"],
                top_videos=row["top_videos"])
    if kind == "anime":
        item["title_raw"] = row["title_raw"]
        item["curve"] = record({k: row[k] for k in _FORECAST}) if row["as_of"] else None
        item.update(forecast_context(row, item["curve"]))
        return decorate(item, blocked)
    item.update(gender=row["gender"], char_id=row["char_id"], char_raw=row["char_raw"], anime_raw=row["anime_raw"])
    if "BILI_BLOCKED" in item["flags"]:
        return decorate(item, blocked)
    return item


@router.get("/stage")
@published_board
def stage(season: str = "", period: Literal["seasonal", "weekly"] = "seasonal"):
    board = repo.get_stage(season_key(season) if season else None, period=period)
    if not board:
        fail(404, "board_not_found", "该季度暂无榜单")

    key = board["season"]
    blocked = bans()
    top = {k: [_summary(row, k, blocked) for row in board[k]] for k in _KINDS}
    localize(top["anime"], preview=True)
    localize(top["male"] + top["female"], character=True, preview=True)
    return dict(season=key, seasons=board["seasons"], boardId=board["board_id"],
                capturedAt=board["captured_at"], indexedAt=board["indexed_at"],
                asOf=board["curve_as_of"],
                modelVersion=board["curve_model_version"],
                period=board["period"], hasWeekly=board["has_weekly"],
                sourceNote=("近 7 天权重更高，含更早的 B 站投稿" if board["period"] == "weekly"
                            else "基于 B 站投稿视频统计"),
                counts=board["counts"], top15=top)
