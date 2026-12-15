from __future__ import annotations

from fastapi import APIRouter, Query, Path

from kizashi.inference.service import service
from backend.rank import names_db

from ..shared import database, fail, record, repo

router = APIRouter(prefix="/api")


def columns(con, table):
    return {row["name"] for row in con.execute("SELECT name FROM pragma_table_info(?)", (table,))}


def add_covers(rows):
    ids = list({r["bgm_id"] for r in rows if r.get("bgm_id") is not None})
    covers = {}
    if ids:
        with database(repo.anime_db) as con:
            if "cover_url" in columns(con, "anime"):
                for start in range(0, len(ids), 900):
                    batch = ids[start:start + 900]
                    marks = ",".join("?" for _ in batch)
                    covers.update((str(r[0]), r[1]) for r in con.execute(
                        f"SELECT bgm_id, NULLIF(trim(cover_url),'') FROM anime WHERE bgm_id IN ({marks})",
                        batch))
    for row in rows:
        row["cover_url"] = covers.get(str(row.get("bgm_id")))


def fill_missing(target, values):
    for key, value in values.items():
        if target.get(key) is None:
            target[key] = value


def latest_metrics(con, table, key, ident, metrics):
    fields = columns(con, table)
    selected = [name for name in metrics if name in fields]
    if ident is None or key not in fields or not selected:
        return {}
    # Historical databases may use a date, a capture timestamp or a snapshot ID.
    order = [f"{name} DESC" for name in (
        "as_of", "snapshot_date", "snap_date", "captured_at", "snapshot_at", "snap_at",
        "recorded_at", "fetched_at", "updated_at", "date", "day", "ts", "snapshot_id", "id"
    ) if name in fields]
    row = con.execute(f"""
        SELECT {','.join(selected)} FROM {table} WHERE {key}=?
        ORDER BY {', '.join(order) or 'rowid DESC'} LIMIT 1
    """, (ident,)).fetchone()
    return dict(row) if row else {}


def credits(con, bid, aid=None):
    result = {}
    links = columns(con, "anime_producer")
    producers = columns(con, "producer")
    link_key, link_val = (("anime_id", aid) if "anime_id" in links and aid is not None
                          else ("bgm_id", bid) if "bgm_id" in links and bid is not None
                          else (None, None))
    if link_key and "producer_id" in links and producers:
        key = "producer_id" if "producer_id" in producers else "id"
        names = [f"NULLIF(p.{k}, '')" for k in ("name", "name_cn", "name_jp", "name_en") if k in producers]
        role = "l.role" if "role" in links else "NULL"
        cat = ", p.category AS category" if "category" in producers else ""
        if names and key in producers:
            result["producers"] = [dict(r) for r in con.execute(f"""
                SELECT coalesce({','.join(names)}, NULL) AS name, {role} AS role{cat}
                FROM anime_producer l JOIN producer p ON p.{key}=l.producer_id
                WHERE l.{link_key}=? ORDER BY l.producer_id
            """, (link_val,)) if r["name"]]
    links = columns(con, "anime_source")
    works = columns(con, "source_work")
    source_keys = ("source_id", "work_id", "source_work_id")
    link = next((k for k in source_keys if k in links), None)
    s_key, s_val = (("anime_id", aid) if "anime_id" in links and aid is not None
                    else ("bgm_id", bid) if "bgm_id" in links and bid is not None
                    else (None, None))
    if link and s_key and works:
        key = next((k for k in (link, *source_keys, "id") if k in works), None)
        if key:
            adapted = "l.adapted_volume" if "adapted_volume" in links else "NULL"
            row = con.execute(f"""
                SELECT w.*, {adapted} AS link_volume
                FROM anime_source l JOIN source_work w ON w.{key}=l.{link}
                WHERE l.{s_key}=? ORDER BY l.{link} LIMIT 1
            """, (s_val,)).fetchone()
            if row:
                work = dict(row)
                result["sourceWork"] = dict(
                    title=work.get("title") or work.get("title_cn") or work.get("title_jp"),
                    sourceType=work.get("source_type"), status=work.get("status"),
                    volumes=work.get("volumes"), chapters=work.get("chapters"),
                    adaptedVolume=work["link_volume"] if work["link_volume"] is not None
                    else work.get("adapted_volume"))
    return result


def cast(con, bid, aid=None):
    # 主库出场表可能还包含客串角色，优先使用完整的出场关系。
    links = con.execute("""
        SELECT s.name FROM sqlite_master s JOIN pragma_table_info(s.name) p
        WHERE s.type='table' AND p.name IN ('anime_id','bgm_id','char_id')
        GROUP BY s.name HAVING sum(p.name='char_id')>=1 AND sum(p.name IN ('anime_id','bgm_id'))>=1
        ORDER BY s.name LIKE '%appear%' DESC, s.name LIKE '%cast%' DESC
    """)
    key = character_key(con)
    for link in links:
        table = link[0].replace('"', '""')
        cols = columns(con, link[0])
        lk, lv = (("anime_id", aid) if "anime_id" in cols and aid is not None
                  else ("bgm_id", bid) if "bgm_id" in cols and bid is not None
                  else (None, None))
        if not lk:
            continue
        role = ", l.role" if "role" in cols else ""
        rows = con.execute(f"""
            SELECT c.*{role} FROM "{table}" l JOIN "character" c ON c.{key}=l.char_id
            WHERE l.{lk}=? ORDER BY l.char_id
        """, (lv,))
        result = [record(r) for r in rows]
        if result:
            return result
    return [dict(rec, char_id=cid, role=role) for cid, role, rec in names_db.lead_cast(bid)] if bid else []


def character_key(con):
    fields = columns(con, "character")
    return next((k for k in ("char_id", "bgm_char_id", "bgm_id", "id", "character_id")
                 if k in fields), "rowid")


def snapshot(bid):
    meta = repo.get_latest_curve_meta()
    if not meta:
        return None
    with database(repo.index_db) as con:
        row = con.execute("""
            SELECT * FROM curve_snapshot WHERE as_of=? AND model_version=? AND bgm_id=?
        """, (*meta, bid)).fetchone()
        return record(row) if row else None


@router.get("/anime/{bgm_id}")
def profile(bgm_id: int = Path(gt=0, lt=2**63), include: str = ""):
    with database(repo.anime_db) as con:
        anime_cols = columns(con, "anime")
        row = con.execute("SELECT * FROM anime WHERE bgm_id=?", (bgm_id,)).fetchone()
        if not row and "anime_id" in anime_cols:
            row = con.execute("SELECT * FROM anime WHERE anime_id=?", (bgm_id,)).fetchone()
        if not row:
            fail(404, "anime_not_found", "没有这部番")
        anime = record(row)
        aid = anime.get("anime_id")
        bid = anime.get("bgm_id")
        ip_id = anime.get("ip_id")
        ip = con.execute("SELECT * FROM ip WHERE ip_id=?", (ip_id,)).fetchone()
        ip = record(ip) if ip else None
        related = credits(con, bid, aid)
        if columns(con, "model_train"):
            extra = con.execute("""SELECT mal_score, mal_members, source_type FROM model_train
                                   WHERE bgm_id=?""", (bid,)).fetchone()
            if extra:
                fill_missing(anime, dict(extra))
        else:
            with database(repo.index_db) as hist:
                snap_cols = columns(hist, "anime_metric_snapshot")
                sk, sv = (("anime_id", aid) if "anime_id" in snap_cols and aid is not None
                          else ("bgm_id", bid))
                fill_missing(anime, latest_metrics(hist, "anime_metric_snapshot", sk, sv, (
                    "mal_score", "mal_members", "bgm_score", "bgm_votes", "bgm_wish",
                    "bgm_doing", "bgm_collect", "bgm_on_hold", "bgm_dropped")))
                metrics = latest_metrics(hist, "ip_metric_snapshot", "ip_id", ip_id,
                                         ("bili_heat", "pixiv_illusts"))
                if ip is not None:
                    fill_missing(ip, metrics)
                fill_missing(anime, metrics)
        if not anime.get("source_type"):
            anime["source_type"] = (related.get("sourceWork", {}).get("sourceType")
                                    or (ip or {}).get("source_type"))
        people = cast(con, bid, aid)
        selected = [k for k in ("anime_id", "bgm_id", "name_cn", "name_jp", "studio", "bgm_score", "bgm_votes")
                    if k in anime_cols]
        order = "bgm_votes DESC" if "bgm_votes" in anime_cols else "bgm_id"
        peers = [record(r) for r in con.execute(f"""
            SELECT {','.join(selected)} FROM anime
            WHERE season=? AND bgm_id<>? ORDER BY {order} LIMIT 10
        """, (anime.get("season"), bid))]
    history = repo.get_anime_history(bid) if bid else []
    if history:
        board = repo.get_board(history[-1]["season"])
        if board:
            peers = [record(r) for r in board["rows"] if r["bgm_id"] != bid][:10]
    curve = snapshot(bid) if bid else None
    detail = service.detail_payload(bid) if (bid and "series" in include.split(",")) else None
    return dict(anime=anime, ip=ip, characters=people, **related,
                heatHistory=[record(r) for r in history],
                ipHistory=[record(r) for r in repo.get_ip_history(ip_id)] if ip_id else [],
                characterRanks=repo.get_anime_characters_in_boards(bid) if bid else [],
                curve=curve, series=detail["series"] if detail else None, peers=peers)


def matches(con, table, key, term, limit):
    fields = columns(con, table)
    names = [k for k in ("name_cn", "name_jp", "name_en", "name", "aliases", "ip_name",
                         "title_cn", "title_jp") if k in fields]
    selected = [key, *names, *(k for k in ("ip_id", "season", "gender", "bgm_score", "cover_url")
                               if k in fields and k != key)]
    conditions = [f"CAST({key} AS TEXT)=:q"]
    conditions.extend(f"instr(lower({name}),lower(:q))" for name in names)
    order = "bgm_votes DESC," if table == "anime" and "bgm_votes" in fields else ""
    rows = con.execute(f"""
        SELECT {','.join(selected)} FROM "{table}" WHERE {' OR '.join(conditions)}
        ORDER BY (CAST({key} AS TEXT)=:q) DESC, {order} {key} LIMIT :n
    """, {"q": term, "n": limit})
    return [record(r) for r in rows]


@router.get("/search")
def search(q: str, limit: int = Query(12, ge=1, le=100)):
    if not q.strip():
        return dict(anime=[], ips=[], characters=[])
    with database(repo.anime_db) as con:
        return dict(anime=matches(con, "anime", "bgm_id", q.strip(), limit),
                    ips=matches(con, "ip", "ip_id", q.strip(), limit),
                    characters=matches(con, "character", character_key(con), q.strip(), limit))
