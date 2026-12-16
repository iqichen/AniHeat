import json

from fastapi import APIRouter, Depends, Request

from kizashi.version import MODEL_NAME
from backend.lib import common, manual_lists
from backend.rank import names_db
from backend.version import APP_VERSION, DB_SCHEMA_VERSION, HEAT_ALGO

from ..auth import require_admin
from ..index import rebuild
from ..shared import current, database, fail, label, repo, season_key, stats
from .anime import aliases_by_id, cast_by_anime

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])


@router.get("/session")
def session():
    return {"admin": True, "ok": True}


@router.get("/catalog")
def catalog(season: str = ""):
    from backend.rank.season import SeasonContext

    context = SeasonContext.from_label(label(season or current()))
    titles = {}
    with database(repo.db_path) as con:
        for item in con.execute("""
            SELECT a.anime_id, a.bgm_id AS bangumi_id, a.ip_id, a.name_cn AS title_cn,
                   a.name_jp AS title_jp, a.start_date,
                   CASE WHEN a.type IN ('剧场版','movie') THEN 'movie' ELSE 'tv' END AS kind,
                   (SELECT bgm_votes FROM anime_metric_snapshot WHERE anime_id=a.anime_id
                    AND bgm_votes IS NOT NULL ORDER BY captured_at DESC, source LIMIT 1) AS bangumi_rating_total,
                   (SELECT bgm_score FROM anime_metric_snapshot WHERE anime_id=a.anime_id
                    AND bgm_score IS NOT NULL ORDER BY captured_at DESC, source LIMIT 1) AS bangumi_rating
            FROM anime a WHERE a.season=? ORDER BY a.start_date, a.bgm_id
        """, (context.db_key,)):
            row = dict(item)
            title = common.row_title(row)
            if title and title not in titles:
                titles[title] = row
        names = aliases_by_id(con, "ip", (row["ip_id"] for row in titles.values()))
        for row in titles.values():
            row["aliases"] = names.get(row["ip_id"], [])
    checks = common.default_anime_checks(list(titles.values()), current=not context.history)
    rows = []
    for (title, row), checked in zip(titles.items(), checks):
        bid = int(row["bangumi_id"]) if row.get("bangumi_id") else None
        status = manual_lists.ban_status(bid) if bid else "none"
        rows.append(dict(id=str(bid) if bid else title, bgmId=bid, title=title,
                         commonName=", ".join(row["aliases"]), kind=row.get("kind") or "tv",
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
    with database(repo.db_path) as con:
        bids = list(dict.fromkeys(map(int, values)))
        anime = dict(con.execute("SELECT bgm_id,anime_id FROM anime WHERE bgm_id IN (SELECT value FROM json_each(?))",
                                 (json.dumps(bids),)))
        people = cast_by_anime(con, anime.values())
        for bid in bids:
            for person in people.get(anime.get(bid), []):
                name = common.split_char_family_name(person["name_cn"] or person["name_jp"] or "")
                if name and person["gender"] in ("M", "F") and person["role"] in ("主角", "配角"):
                    terms = [a for a in person["aliases"] if a != name]
                    rows.append(dict(bgmId=bid, charId=person["char_id"], name=name, aliases=", ".join(terms)))
    return {"rows": rows}


def status(request):
    jobs = request.app.state.heat_scheduler
    return jobs.status_payload() if jobs else dict(status="idle", queue=[], running=False)


@router.get("/health")
async def health(request: Request):
    return dict(stats=stats(), appVersion=APP_VERSION, dbSchemaVersion=DB_SCHEMA_VERSION,
                heatAlgo=HEAT_ALGO,
                modelVersion=MODEL_NAME, jobs=status(request))


@router.post("/index/rebuild")
def rebuild_index():
    return rebuild()


@router.get("/jobs")
async def listing(request: Request):
    jobs = request.app.state.heat_scheduler
    return dict(**status(request), items=jobs.items() if jobs else [])


def scheduler_for(request):
    jobs = request.app.state.heat_scheduler
    if not jobs:
        fail(503, "jobs_disabled", "后台任务未启用")
    return jobs


@router.post("/jobs", status_code=202)
async def start(request: Request, body: dict):
    jobs = scheduler_for(request)
    key = season_key(str(body.get("season") or ""))
    if body.keys() - {"season", "period", "deepCount"}:
        fail(400, "invalid_job", "仅支持 season、period、deepCount")
    count = body.get("deepCount", 20)
    if type(count) is not int or count < 0:
        fail(400, "invalid_job", "deepCount 必须为非负整数")
    try:
        return jobs.submit_board(key, period_type=body.get("period", "seasonal"), deep_count=count)
    except ValueError as exc:
        fail(400, "invalid_job", str(exc))


@router.post("/aliases/sync", status_code=202)
async def sync_aliases(request: Request, body: dict):
    jobs = scheduler_for(request)
    key = season_key(str(body.get("season") or ""))
    limit, force = body.get("limit"), body.get("force", False)
    if limit is not None and (type(limit) is not int or limit < 1):
        fail(400, "invalid_job", "limit 必须为正整数或 null")
    if not isinstance(force, bool):
        fail(400, "invalid_job", "force 必须为布尔值")
    return jobs.submit_alias_sync(key, limit=limit, force=force)


@router.get("/jobs/{job_id}")
async def job_detail(request: Request, job_id: str):
    jobs = request.app.state.heat_scheduler
    if jobs:
        for item in jobs.items():
            if item["jobId"] == job_id:
                if item["status"] == "running":
                    return {**jobs.status_payload(job_id), **item}
                return item
    fail(404, "job_not_found", "任务不存在")


@router.delete("/jobs/{job_id}")
async def cancel(request: Request, job_id: str):
    jobs = request.app.state.heat_scheduler
    result = jobs.cancel(job_id) if jobs else None
    if not result or not result["ok"]:
        fail(404, "job_not_found", "任务已结束或不存在")
    return result
