from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query, Request

from backend.heat import HeatScheduler, HeatStore
from backend.lib import common, config, manual_lists
from backend.rank.names_db import ban_label

from ..shared import current, fail, record, repo, season_key
from .anime import add_covers

router = APIRouter(prefix="/api/heat")


@router.get("/seasons")
def seasons():
    now = current()
    options = [season_key(s) for s in common.build_season_options()]
    return dict(seasons=repo.list_seasons(), currentSeason=now,
                openSeasons=sorted((s for s in options if int(s[:4]) >= config.RANK_OPEN_FROM_YEAR
                                    and s <= now), reverse=True))


def decorate(row):
    item = record(row)
    bid = item.get("bgm_id")
    item["banLabel"] = ban_label(manual_lists.ban_status(bid)) if bid else ""
    return item


def heat_store():
    return HeatStore(db_path=repo.anime_db)


def weekly_board(key, limit=50):
    data = heat_store().get_board(key, period_type="weekly", limit=limit)
    if not data:
        fail(404, "weekly_board_not_found", "该季度暂无周榜")
    rows = [decorate(entry) for entry in data["entries"]]
    add_covers(rows)
    return dict(data, entries=rows, rows=rows)


@router.get("/weekly")
def weekly(season: str = "", limit: int = Query(30, ge=1, le=100)):
    return weekly_board(season_key(season or current()), limit)


@router.get("/weekly/runs")
def weekly_runs(season: str = "", limit: int = Query(20, ge=1, le=100)):
    key = season_key(season or current())
    return dict(season=key, runs=heat_store().list_weekly_runs(key, limit=limit))


def enrich_season(key, rows):
    latest = heat_store().get_board(key, period_type="seasonal", limit=2**31 - 1)
    if not latest:
        return
    entries = latest["entries"]
    anime = {e["anime_id"]: e for e in entries if e.get("anime_id")}
    bgm = {e["bgm_id"]: e for e in entries if e.get("bgm_id")}
    fields = ("top_videos", "up_count", "video_count", "rank_delta", "flags")
    for row in rows:
        entry = anime.get(row.get("anime_id")) or bgm.get(row.get("bgm_id"))
        if entry:
            row.update({field: entry[field] for field in fields})


@router.get("/board")
def board(season: str, type: Literal["anime", "male", "female"] = "anime",
          period: Literal["seasonal", "weekly"] = "seasonal"):
    key = season_key(season)
    if type == "anime" and period == "weekly":
        return weekly_board(key)
    data = repo.get_board(key, type)
    if not data:
        fail(404, "board_not_found", "该季度暂无榜单")
    data.update(rows=[decorate(r) for r in data["rows"]], hasPoster=True,
                posterUrl=f"/api/poster?season={key}&v={data['board_id']}")
    if type == "anime":
        enrich_season(key, data["rows"])
        add_covers(data["rows"])
    return data


@router.get("/trend")
def trend(ipId: str = "", charId: int | None = Query(None, gt=0, lt=2**63)):
    if bool(ipId.strip()) == (charId is not None):
        fail(400, "invalid_target", "请指定一个 IP 或角色")
    rows = repo.get_ip_history(ipId.strip()) if ipId.strip() else repo.get_char_history(charId)
    items = [record(r) for r in rows]
    if ipId.strip():
        add_covers(items)
    return dict(ipId=ipId or None, charId=charId, rows=items)


@router.get("")
async def live_heat(request: Request, anime_id: int | None = None, bgm_id: str = "",
                    ip_id: str = "", force: bool = False):
    ip_id = ip_id.strip()
    if not (ip_id or anime_id or bgm_id):
        fail(400, "invalid_target", "请指定番剧或 IP")
    if (anime_id is not None and not 0 < anime_id < 2**63
            or bgm_id and (not bgm_id.isdecimal() or len(bgm_id) > 19 or not 0 < int(bgm_id) < 2**63)
            or ip_id.isdecimal() and (len(ip_id) > 19 or int(ip_id) >= 2**63)):
        fail(400, "invalid_target", "番剧编号无效")
    scheduler = request.app.state.heat_scheduler
    target = dict(anime_id=anime_id, bgm_id=int(bgm_id) if bgm_id else None, ip_id=ip_id)
    try:
        if scheduler is None:
            return await HeatScheduler(store=heat_store()).lookup_ip_heat(**target, cache_only=True)
        return await scheduler.lookup_ip_heat(**target, force=force)
    except LookupError as exc:
        fail(404, "heat_not_found", str(exc))
    except ValueError as exc:
        fail(400, "invalid_target", str(exc))
    except RuntimeError as exc:
        if scheduler is None:
            fail(503, "jobs_disabled", str(exc))
        fail(502, "heat_error", str(exc))
