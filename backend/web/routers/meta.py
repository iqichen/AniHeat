from contextlib import closing
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ..echo import model_info
from backend.lib import db, timeutil
from backend.version import APP_VERSION
from backend.server.traffic import record
from backend.server.visits import visits

from ..shared import current, fail, repo, stats

router = APIRouter(prefix="/api")


@router.get("/meta")
def meta():
    batch = repo.get_latest_curve_meta()
    return dict(appVersion=APP_VERSION, currentSeason=current(), model=model_info(), stats=stats(),
                modelVersion=batch[1] if batch else None,
                asOf=batch[0] if batch else timeutil.today_str())


@router.get("/visits")
def counts():
    return visits.today_payload()


@router.post("/event")
def event(body: dict):
    kind = body.get("kind") or body.get("type") or body.get("event")
    if kind == "visit":
        return dict(ok=True, visits=visits.record_visit())
    if kind not in ("save", "curve_open", "curve_export"):
        fail(400, "invalid_event", "事件类型无效")
    key = str(body.get("bgmId") or body.get("season") or "")[:160]
    with visits.mu, closing(db.web()) as con:
        db.bump_daily(con, timeutil.today_str(), kind, key)
    return {"ok": True}


class PageView(BaseModel):
    visitor: str = Field(pattern=r"^[a-f0-9]{32}$")
    page: Literal["home", "anime", "male", "female", "discover", "sequel", "detail", "character"]
    charId: int | None = Field(None, gt=0, lt=2**53)
    season: str | None = Field(None, pattern=r"^20[0-9]{2}-(01|04|07|10)$")
    bgmId: int | None = Field(None, gt=0, lt=2**53)
    source: str = Field("direct", max_length=120, pattern=r"^[a-z0-9.-]+$")
    device: Literal["mobile", "desktop", "tablet"]


@router.post("/views", status_code=204)
def page_view(view: PageView, request: Request):
    if request.headers.get("sec-fetch-site") == "cross-site":
        fail(403, "cross_site", "仅接受本站访问")
    if (view.page == "character") != (view.charId is not None):
        fail(400, "invalid_character", "角色编号无效")
    if (view.page == "detail") != (view.bgmId is not None):
        fail(400, "invalid_detail", "详情编号无效")
    if view.page in ("home", "anime", "male", "female"):
        if not view.season:
            fail(400, "invalid_season", "缺少季度")
    elif view.season:
        fail(400, "invalid_season", "不支持的季度")
    record(view.visitor, view.page, view.season, view.bgmId, view.source, view.device, view.charId)
