from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, Query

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


@router.get("/board")
def board(season: str, type: Literal["anime", "male", "female"] = "anime"):
    key = season_key(season)
    data = repo.get_board(key, type)
    if not data:
        fail(404, "board_not_found", "该季度暂无榜单")
    data.update(rows=[decorate(r) for r in data["rows"]], hasPoster=True,
                posterUrl=f"/api/poster?season={key}&v={data['board_id']}")
    if type == "anime":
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
def live_heat(bgm_id: str = "", name: str = "", start: str = ""):
    from backend.server import api
    if not (bgm_id or name.strip()):
        fail(400, "invalid_target", "请指定番剧")
    if bgm_id and (not bgm_id.isdecimal() or len(bgm_id) > 19 or int(bgm_id) >= 2**63):
        fail(400, "invalid_target", "番剧编号无效")
    response = api.heat({"bgm_id": [bgm_id], "name": [name], "start": [start]})
    status = (getattr(response, "status", None) or getattr(response, "status_code", None)
              or getattr(response, "code", None))
    body = getattr(response, "body", None)
    if body is None:
        body = response.data
    data = body if isinstance(body, dict) else json.loads(body)
    if status is None:
        fail(502, "heat_error", "无法解析热度响应")
    if status >= 400:
        fail(status, "heat_error", data.get("message", "查询失败"))
    return data
