from contextlib import closing
from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response

from backend.lib import db, timeutil
from backend.server.traffic import activity, report
from ..auth import require_admin
from ..shared import fail, repo

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])


@router.get("/session")
def session():
    return {"admin": True, "ok": True}


@router.get("/activity")
def visitor_activity(response: Response, anchor: int, start: date, end: date, before: int | None = None):
    response.headers["Cache-Control"] = "private, no-store"
    if not 0 < anchor < 2**53 or not start <= end <= timeutil.today() or (before is not None and not 0 < before <= anchor):
        fail(400, "invalid_activity", "请检查访问记录范围")
    return activity(anchor, start, end, before, repo.db_path)


@router.get("/traffic")
def traffic(request: Request, response: Response, period: Literal["today", "yesterday", "week", "month", "all", "custom"] = "week",
            start: date | None = None, end: date | None = None):
    response.headers["Cache-Control"] = "private, no-store"
    today = timeutil.today()
    if period == "custom":
        if not start or not end or not date(1970, 1, 1) <= start <= end <= today:
            fail(400, "invalid_dates", "请检查日期范围")
    elif period == "all":
        with closing(db.traffic()) as con:
            first = con.execute("SELECT min(day) FROM page_view").fetchone()[0]
        start, end = date.fromisoformat(first) if first else today, today
    else:
        end = today - timedelta(days=int(period == "yesterday"))
        start = end - timedelta(days={"week": 6, "month": 29}.get(period, 0))
    return dict(report(start, end, repo.db_path), sample=getattr(request.app.state, "sample", False))
