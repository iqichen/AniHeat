from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Query

from kizashi.version import model_info
from kizashi.inference.service import service

from ..shared import ApiResponse, database, fail, record, repo
from .anime import columns

router = APIRouter(prefix="/api/curve")
_SORTS = {"pRemain": "p_remain", "pTotal": "p_total", "pNext90": "p_next_90",
          "pNext30": "p_next_30"}


def ranked(status, sort, year, q, limit, offset):
    meta = repo.get_latest_curve_meta()
    result = dict(items=[], total=0, model=model_info(), asOf=meta[0] if meta else None)
    if not meta:
        return result
    where = ["c.as_of=?", "c.model_version=?"]
    args = list(meta)
    if status != "all":
        where.append("c.status=?")
        args.append(status)
    if q:
        where.append("""(instr(lower(a.name_cn),lower(?)) OR instr(lower(a.name_jp),lower(?))
                      OR CAST(c.bgm_id AS TEXT)=?)""")
        args.extend([q.strip()] * 3)
    with database(repo.index_db) as con:
        con.execute("ATTACH DATABASE ? AS catalog",
                    (Path(repo.anime_db).resolve().as_uri() + "?mode=ro",))
        fields = {r["name"] for r in con.execute("PRAGMA catalog.table_info(anime)")}
        train = {r["name"] for r in con.execute("PRAGMA catalog.table_info(model_train)")}
        cover = "NULLIF(trim(a.cover_url),'')" if "cover_url" in fields else "NULL"
        source = "FROM curve_snapshot c LEFT JOIN catalog.anime a ON c.bgm_id=a.bgm_id"
        if train:
            source += " LEFT JOIN catalog.model_train m ON c.bgm_id=m.bgm_id"
        start = "coalesce(a.start_date,m.start_date)" if "start_date" in train else "a.start_date"
        end = "coalesce(a.end_date,m.end_date)" if "end_date" in train else "a.end_date"
        if year:
            where.append(f"substr({start},1,4)=?")
            args.append(str(year))
        source += " WHERE " + " AND ".join(where)
        result["total"] = con.execute("SELECT count(*) " + source, args).fetchone()[0]
        rows = con.execute(f"""
            SELECT c.*, a.name_cn, a.name_jp, a.studio,
                   {start} AS start_date, {end} AS end_date, {cover} AS cover_url
            {source} ORDER BY c.{_SORTS[sort]} DESC, c.bgm_id LIMIT ? OFFSET ?
        """, [*args, limit, offset])
        result["items"] = [record(r) for r in rows]
    return result


@router.get("/list")
def curve_list(status: Literal["pending", "announced", "completed", "all"] = "pending",
               sort: Literal["pRemain", "pTotal", "pNext90"] = "pRemain",
               year: str = "", q: str = "", limit: int = Query(100, ge=1, le=500),
               offset: int = Query(0, ge=0, le=2**31-1)):
    if year and (len(year) != 4 or not year.isdecimal()):
        fail(400, "invalid_year", "年份格式无效")
    return ranked(status, sort, year, q, limit, offset)


@router.get("/windows")
def windows(limit: int = Query(30, ge=1, le=500)):
    rows = repo.get_golden_windows(limit)
    if rows:
        with database(repo.anime_db) as con:
            marks = ",".join("?" for _ in rows)
            cover = "NULLIF(trim(cover_url),'')" if "cover_url" in columns(con, "anime") else "NULL"
            titles = {r["bgm_id"]: dict(r) for r in con.execute(f"""
                SELECT bgm_id,name_cn,name_jp,studio,start_date,end_date,{cover} AS cover_url
                FROM anime WHERE bgm_id IN ({marks})
            """, [r["bgm_id"] for r in rows])}
        for row in rows:
            row.update(titles.get(row["bgm_id"], {"cover_url": None}))
    meta = repo.get_latest_curve_meta()
    return dict(items=[record(r) for r in rows], asOf=meta[0] if meta else None, model=model_info())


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
    body = service.detail_body(bgm_id)
    if not body:
        fail(404, "curve_not_found", "没有这部番的曲线")
    return json.loads(body)
