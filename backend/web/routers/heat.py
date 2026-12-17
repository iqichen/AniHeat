from __future__ import annotations

from contextlib import closing
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request

from backend.heat import HeatScheduler, HeatStore
from backend.lib import common, config, db, manual_lists, timeutil

from ..auth import require_admin
from ..cover_store import localize
from ..shared import current, database, fail, published_board, record, repo, season_key
from .anime import add_char_covers, add_covers

router = APIRouter(prefix="/api/heat")


@router.get("/seasons")
def seasons(period: Literal["seasonal", "weekly"] = "seasonal"):
    now = current()
    options = [season_key(s) for s in common.build_season_options()]
    return dict(seasons=repo.list_seasons(period), currentSeason=now,
                openSeasons=sorted((s for s in options if int(s[:4]) >= config.RANK_OPEN_FROM_YEAR
                                    and s <= now), reverse=True))


@router.get("/hall")
def hall():
    with database(repo.db_path) as con:
        rows = [dict(row) for row in con.execute("""
            WITH entries AS (
                SELECT r.season, e.anime_id, e.title AS title_raw, e.rank, e.score,
                       count(*) OVER (PARTITION BY r.run_id) AS anime_count
                FROM ranking_run r JOIN ranking_entry e USING(run_id)
                WHERE r.period_type='seasonal' AND r.is_current=1 AND r.status<>'draft'
                  AND e.entity_type='anime'
            ), peaks AS (
                SELECT *, row_number() OVER (
                    PARTITION BY anime_id ORDER BY score DESC, season DESC, rank
                ) AS position
                FROM entries WHERE anime_id IS NOT NULL
            ), top50 AS (
                SELECT * FROM peaks WHERE position=1
                ORDER BY score DESC, season DESC, anime_id LIMIT 50
            ), selections AS (
                SELECT season, anime_id, title_raw, score, anime_count, NULL AS rank
                FROM entries WHERE rank=1
                UNION ALL
                SELECT season, anime_id, title_raw, score, NULL, rank FROM top50
            )
            SELECT s.*, a.bgm_id, a.name_cn, a.cover_url
            FROM selections s LEFT JOIN anime a USING(anime_id)
            ORDER BY s.rank IS NULL DESC, CASE WHEN s.rank IS NULL THEN s.season END DESC,
                     s.score DESC, s.season DESC, s.anime_id
        """)]
    champions, hall = [], []
    for row in localize(rows, preview=True):
        if row["rank"] is None:
            del row["rank"]
            champions.append(row)
        else:
            del row["anime_count"]
            hall.append(row)
    return dict(champions=champions, hall=hall)


def decorate(row, bans=None):
    item = record(row)
    bid = item.get("bgm_id")
    if bid:
        status = manual_lists.ban_status(bid) if bans is None else bans.get(int(bid))
        item["banLabel"] = manual_lists.ban_label(status)
    else:
        item["banLabel"] = ""
    return item


def heat_store():
    return HeatStore(db_path=repo.db_path)


def weekly_board(key, limit=50):
    data = repo.get_board(key, period="weekly")
    if not data:
        fail(404, "weekly_board_not_found", "该季度暂无周榜")
    bans = manual_lists.bans()
    rows = [decorate(entry, bans) for entry in data["rows"][:limit]]
    add_covers(rows)
    return dict(data, entries=rows, rows=rows)


@router.get("/weekly")
def weekly(season: str = "", limit: int = Query(30, ge=1, le=100)):
    return weekly_board(season_key(season or current()), limit)


@router.get("/weekly/runs")
def weekly_runs(season: str = "", limit: int = Query(20, ge=1, le=100)):
    key = season_key(season or current())
    return dict(season=key, runs=repo.list_weekly_runs(key, limit=limit))


@router.get("/board")
@published_board
def board(season: str, type: Literal["anime", "male", "female"] = "anime",
          period: Literal["seasonal", "weekly"] = "seasonal"):
    key = season_key(season)
    data = repo.get_board(key, type, period=period)
    if not data:
        if period == "weekly":
            fail(404, "weekly_board_not_found", "该季度暂无周榜")
        fail(404, "board_not_found", "该季度暂无榜单")
    bans = manual_lists.bans()
    data["rows"] = [decorate(r, bans) for r in data["rows"]]
    if type in ("male", "female"):
        add_char_covers(data["rows"], preview=True)
    else:
        add_covers(data["rows"], preview=True)
    if period == "weekly" and type == "anime":
        data["entries"] = data["rows"]
    return data


@router.get("/trend")
def trend(ipId: str = "", charId: int | None = Query(None, gt=0, lt=2**63),
          period: Literal["seasonal", "weekly"] = "seasonal"):
    if bool(ipId.strip()) == (charId is not None):
        fail(400, "invalid_target", "请指定一个 IP 或角色")
    rows = repo.get_ip_history(ipId.strip(), period) if ipId.strip() else repo.get_char_history(charId, period)
    items = [record(r) for r in rows]
    work = None
    if charId and not items:
        # A searchable character may have an appearance but no ranking yet.
        with database(repo.db_path) as con:
            row = con.execute("""
                SELECT c.char_id, a.anime_id, a.bgm_id, a.name_cn, a.name_jp, c.gender
                FROM appearance p JOIN anime a USING(anime_id) JOIN character c USING(char_id)
                WHERE p.char_id=? ORDER BY a.bgm_id IS NULL, a.start_date DESC, a.anime_id LIMIT 1
            """, (charId,)).fetchone()
            work = record(row) if row else None
    if charId:
        add_char_covers([work] if work else items)
    else:
        add_covers(items)
    return dict(ipId=ipId or None, charId=charId, rows=items, work=work)


def _reserve_refresh(ip_id: str):
    # web.db 的条件写入跨请求和进程互斥，在发起网络请求前占用冷却窗口。
    now = timeutil.ts()
    with closing(db.web()) as con:
        changed = con.execute("""
            INSERT INTO heat_force_cooldown(ip_id,next_allowed) VALUES(?,?)
            ON CONFLICT(ip_id) DO UPDATE SET next_allowed=excluded.next_allowed
            WHERE heat_force_cooldown.next_allowed <= ?
        """, (ip_id, now + 600, now)).rowcount
    if not changed:
        fail(429, "heat_cooldown", "同一 IP 每 10 分钟只能强制刷新一次")


@router.get("")
async def live_heat(request: Request, anime_id: int | None = None, bgm_id: str = "",
                    ip_id: str = "", force: bool = False):
    if force:
        try:
            require_admin(request)
        except HTTPException as exc:
            if exc.status_code == 503:
                fail(403, "forbidden", "未启用管理员强制刷新")
            raise
    ip_id = ip_id.strip()
    if not (ip_id or anime_id or bgm_id):
        fail(400, "invalid_target", "请指定番剧或 IP")
    if (anime_id is not None and not 0 < anime_id < 2**63
            or bgm_id and (not bgm_id.isdecimal() or len(bgm_id) > 19 or not 0 < int(bgm_id) < 2**63)
            or ip_id.isdecimal() and (len(ip_id) > 19 or int(ip_id) >= 2**63)):
        fail(400, "invalid_target", "番剧编号无效")
    scheduler = request.app.state.heat_scheduler
    target = dict(anime_id=anime_id, bgm_id=int(bgm_id) if bgm_id else None, ip_id=ip_id)
    if force:
        by = "ip_id" if ip_id else "anime_id" if anime_id else "bgm_id"
        resolved = heat_store().load_ip_target(target[by], by=by)
        if not resolved:
            fail(404, "heat_not_found", "找不到该番剧或 IP")
        _reserve_refresh(resolved.ip_id)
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
