from fastapi import APIRouter, Depends, Request

from kizashi.version import MODEL_NAME
from backend.lib import common
from backend.rank import names_db

from ..auth import require_admin
from ..index import rebuild
from ..shared import current, fail, label, stats
from .media import poster_response

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])


@router.get("/session")
def session():
    return {"admin": True, "ok": True}


@router.get("/catalog")
def catalog(season: str = ""):
    # 只读目录不导入 server.boards，其 runtime 在导入时启动排行线程。
    from backend.animedb.catalog_sync import rows_for_season
    from backend.rank.season import SeasonContext

    context = SeasonContext.from_label(label(season or current()))
    titles = {}
    for row in rows_for_season(context.key):
        title = common.row_title(row)
        if title:
            titles.setdefault(title, row)
    checks = common.default_anime_checks(list(titles.values()), current=not context.history)
    rows = []
    for (title, row), checked in zip(titles.items(), checks):
        bid = int(row["bangumi_id"]) if row.get("bangumi_id") else None
        _, aliases = names_db.ip_cn_and_aliases(bid)
        status = row.get("ban_status") or "none"
        rows.append(dict(id=str(bid) if bid else title, bgmId=bid, title=title,
                         commonName=", ".join(aliases), kind=row.get("kind") or "tv",
                         ratingCount=common.bangumi_rating_total(row), compute=checked,
                         banStatus=status, banLabel=names_db.ban_label(status)))
    rows.sort(key=lambda r: (not r["compute"], -r["ratingCount"], r["title"]))
    return dict(season=context.label, rows=rows)


@router.get("/catalog/chars")
def chars(ids: str):
    values = [s.strip() for s in ids.split(",") if s.strip()]
    if any(not s.isdecimal() or len(s) > 18 for s in values):
        fail(400, "invalid_ids", "番剧编号无效")
    rows = []
    for bid in dict.fromkeys(map(int, values)):
        for cid, _, person in sorted(names_db.lead_cast(bid), key=lambda p: int(p[0])):
            name = common.split_char_family_name(person.get("name_cn") or person.get("name_jp") or "")
            if name and person.get("gender") in ("男", "女"):
                aliases = [a for a in person.get("aliases") or [] if a and a != name]
                rows.append(dict(bgmId=bid, charId=int(cid), name=name, aliases=", ".join(aliases)))
    return {"rows": rows}


def status(request):
    jobs = request.app.state.jobs
    return jobs.status_payload(admin=True) if jobs else dict(status="idle", queue=[], running=False)


@router.get("/health")
def health(request: Request):
    return dict(stats=stats(), modelVersion=MODEL_NAME, jobs=status(request))


@router.post("/index/rebuild")
def rebuild_index():
    return rebuild()


@router.get("/jobs")
def listing(request: Request):
    jobs = request.app.state.jobs
    return dict(**status(request), items=jobs.items() if jobs else [])


@router.post("/jobs", status_code=202)
def start(request: Request, body: dict):
    jobs = request.app.state.jobs
    if not jobs:
        fail(503, "jobs_disabled", "后台任务未启用")
    body["season"] = label(str(body.get("season") or ""))
    try:
        return jobs.start(body, admin=True)
    except ValueError as exc:
        fail(400, "invalid_job", str(exc))


@router.get("/jobs/{job_id}")
def job_detail(request: Request, job_id: str):
    jobs = request.app.state.jobs
    if jobs:
        for item in jobs.items():
            if item["jobId"] == job_id:
                if item["status"] == "running":
                    return {**jobs.status_payload(job_id, admin=True), **item}
                return item
    fail(404, "job_not_found", "任务不存在")


@router.delete("/jobs/{job_id}")
def cancel(request: Request, job_id: str):
    jobs = request.app.state.jobs
    result = jobs.cancel(job_id) if jobs else None
    if not result or not result["ok"]:
        fail(404, "job_not_found", "任务已结束或不存在")
    return result


@router.get("/jobs/{job_id}/poster")
def job_poster(request: Request, job_id: str):
    job = job_detail(request, job_id)
    if job["status"] != "done":
        fail(409, "poster_pending", "本轮尚无海报")
    return poster_response(job["season"], job_id)
