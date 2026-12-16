from contextlib import closing

from fastapi import APIRouter

from kizashi.version import MODEL_NAME, model_info
from backend.lib import db, timeutil
from backend.server.visits import visits

from ..shared import current, fail, repo, stats

router = APIRouter(prefix="/api")


@router.get("/meta")
def meta():
    batch = repo.get_latest_curve_meta()
    return dict(currentSeason=current(), model=model_info(), stats=stats(),
                modelVersion=batch[1] if batch else MODEL_NAME,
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
