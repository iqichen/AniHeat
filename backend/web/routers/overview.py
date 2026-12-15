from contextlib import closing
from random import choice

from fastapi import APIRouter

from kizashi.version import MODEL_NAME, model_info
from backend.lib import db, timeutil
from backend.server.visits import visits

from ..shared import current, fail, record, repo, season_key, stats
from .anime import add_covers
from .curve import ranked
from .heat import decorate
from .media import quotes

router = APIRouter(prefix="/api")


@router.get("/meta")
def meta():
    batch = repo.get_latest_curve_meta()
    return dict(currentSeason=current(), model=model_info(), stats=stats(),
                modelVersion=batch[1] if batch else MODEL_NAME,
                asOf=batch[0] if batch else timeutil.today_str())


@router.get("/overview")
def overview(season: str = ""):
    seasons = repo.list_seasons()
    key = season_key(season) if season else (seasons[0]["season"] if seasons else current())
    boards = repo.get_boards(key)
    top = {}
    for kind, n in (("anime", 10), ("male", 6), ("female", 6)):
        top[kind] = [decorate(r) for r in boards[kind][:n]] if boards else []
    lines = quotes()
    q_season = key
    groups = repo.group_quadrants(boards["anime"] if boards else [])
    if not season and not any(v for k, v in groups.items() if k != "unknown"):
        for item in seasons[1:8]:
            cand = repo.get_quadrants(item["season"])
            if any(v for k, v in cand.items() if k != "unknown"):
                q_season, groups = item["season"], cand
                break
    quadrants = {k: [record(r) for r in rows] for k, rows in groups.items()}
    add_covers(top["anime"] + [r for rows in quadrants.values() for r in rows])
    return dict(**meta(), season=key, quadrantSeason=q_season, heatTop=top,
                sequelTop=ranked("pending", "pRemain", "", "", 8, 0)["items"],
                goldenWindows=ranked("pending", "pNext30", "", "", 8, 0)["items"],
                quadrants=quadrants,
                quote=choice(lines) if lines else None)


@router.get("/visits")
def counts():
    return visits.today_payload()


@router.post("/event")
def event(body: dict):
    kind = body.get("kind") or body.get("type") or body.get("event")
    if kind == "visit":
        return dict(ok=True, visits=visits.record_visit())
    if kind not in ("save", "curve_open", "curve_export", "music_play"):
        fail(400, "invalid_event", "事件类型无效")
    key = str(body.get("bgmId") or body.get("track") or body.get("season") or "")[:160]
    with visits.mu, closing(db.web()) as con:
        db.bump_daily(con, timeutil.today_str(), kind, key)
    return {"ok": True}
