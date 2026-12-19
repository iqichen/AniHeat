from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query

from ..echo import model_info
from ..echo import service

from ..cover_store import localize
from ..shared import ApiResponse, database, fail, record, repo, season_key

router = APIRouter(prefix="/api/curve")
# record() returns null for completed titles. Sort by that public value before pagination.
_TOTAL = "CASE WHEN c.status='completed' THEN NULL ELSE c.p_total END DESC NULLS LAST"
_SORTS = {
    "pRemain": "c.p_remain DESC NULLS LAST",
    "pTotal": _TOTAL,
    "pNext90": "c.p_next_90 DESC NULLS LAST",
    "pNext30": "c.p_next_30 DESC NULLS LAST",
    "announceDate": ("CASE WHEN c.announce_date IS NULL OR c.announce_date='' THEN 1 ELSE 0 END, "
                     f"c.announce_date DESC, {_TOTAL}"),
    "startDate": ("CASE WHEN a.start_date IS NULL OR a.start_date='' THEN 1 ELSE 0 END, "
                  f"a.start_date DESC, {_TOTAL}"),
}


def ranked(status, sort, year, q, limit, offset, season=""):
    meta = repo.get_latest_curve_meta()
    result = dict(items=[], total=0, model=model_info(), asOf=meta[0] if meta else None)
    if not meta:
        return result
    where = ["c.as_of=?", "c.model_version=?"]
    args = list(meta)
    if status != "all":
        where.append("c.status=?")
        args.append(status)
    if status == "pending":
        where.append("c.prediction_source IS NOT 'prior_only'")
    q = q.strip()
    if q:
        where.append("""(instr(lower(a.name_cn),lower(?)) OR instr(lower(a.name_jp),lower(?))
                      OR instr(lower(a.name_en),lower(?)) OR CAST(a.bgm_id AS TEXT)=?)""")
        args.extend([q] * 4)
    if year:
        where.append("substr(a.start_date,1,4)=?")
        args.append(str(year))
    if season:
        where.append("a.season=?")
        args.append(season)
    with database(repo.db_path) as con:
        # A same-day re-publication can replace this batch between the count and the page.
        con.execute("BEGIN")
        source = "FROM curve_snapshot c JOIN anime a ON a.anime_id = c.anime_id"
        source += " WHERE " + " AND ".join(where)
        result["total"] = con.execute("SELECT count(*) " + source, args).fetchone()[0]
        rows = con.execute(f"""
            SELECT c.*, a.bgm_id, a.name_cn, a.name_jp, a.studio, a.season,
                   a.start_date, a.end_date, NULLIF(trim(a.cover_url),'') AS cover_url
            {source} ORDER BY {_SORTS[sort]}, a.bgm_id, c.anime_id LIMIT ? OFFSET ?
        """, [*args, limit, offset])
        result["items"] = localize([record(r) for r in rows], preview=True)
    return result


@router.get("/list")
def curve_list(status: Literal["pending", "announced", "completed", "all"] = "pending",
               sort: Literal["pRemain", "pTotal", "pNext90", "pNext30", "announceDate", "startDate"] = "pRemain",
               year: str = "", q: str = "", limit: int = Query(100, ge=1, le=500),
               offset: int = Query(0, ge=0, le=2**31-1), season: str = ""):
    if year and (len(year) != 4 or not year.isdecimal()):
        fail(400, "invalid_year", "年份格式无效")
    return ranked(status, sort, year, q, limit, offset, season_key(season) if season else "")


@router.get("/windows")
def windows(limit: int = Query(30, ge=1, le=500)):
    rows = repo.get_golden_windows(limit)
    if rows:
        with database(repo.db_path) as con:
            marks = ",".join("?" for _ in rows)
            titles = {r["anime_id"]: dict(r) for r in con.execute(f"""
                SELECT anime_id,name_cn,name_jp,studio,start_date,end_date,NULLIF(trim(cover_url),'') AS cover_url
                FROM anime WHERE anime_id IN ({marks})
            """, [r["anime_id"] for r in rows])}
        for row in rows:
            row.update(titles.get(row["anime_id"], {"cover_url": None}))
    meta = (rows[0]["as_of"], rows[0]["model_version"]) if rows else repo.get_latest_curve_meta()
    return dict(items=localize([record(r) for r in rows], preview=True), asOf=meta[0] if meta else None, model=model_info())


@router.get("/model")
def model():
    return model_info()


@router.get("/detail")
def detail(bgm_id: int):
    pending = service.pending()
    if pending:
        if pending["status"] == "error":
            fail(503, "curve_unavailable", pending["message"])
        return ApiResponse(pending, status_code=202)
    body = service.detail_payload(bgm_id)
    if not body:
        fail(404, "curve_not_found", "没有这部番的曲线")
    return body
