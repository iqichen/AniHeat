from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, Query, Path

from backend.heat_index.repository import latest_curve_meta
from backend.lib import timeutil
from ..cover_store import localize
from ..echo import same_batch, service
from ..shared import current, database, fail, record, repo, season_key

router = APIRouter(prefix="/api")


def forecast_context(meta, curve):
    day = timeutil.today()
    today = day.isoformat()
    current_season = f"{day.year}-{(day.month - 1) // 3 * 3 + 1:02d}"
    source = (curve or {}).get("prediction_source")
    status = (curve or {}).get("status")
    airing = meta.get("airing_status")
    if status in ("announced", "completed"):
        state = status
    elif curve and source in ("model", "prior_only") and curve.get("p_remain") is not None:
        state = "prior_only" if source == "prior_only" else "ready"
    elif (meta.get("s2_announce_date") and meta["s2_announce_date"] <= today) or (
        not meta.get("s2_announce_date") and meta.get("seq_status") == "announced"
    ):
        state = "announced"
    elif meta.get("seq_status") == "completed":
        state = "completed"
    elif not meta.get("end_date") and (
        str(airing).lower() in {"airing", "releasing", "currently airing", "在播", "连载中"}
        or (not airing and meta.get("start_date") and meta["start_date"] <= today
            and meta.get("season") == current_season)
    ):
        state = "airing_no_end_date"
    elif not all(meta.get(k) for k in ("bgm_id", "mal_id", "start_date", "end_date")):
        state = "missing_metadata"
    else:
        # This site only reads published snapshots. No job state is available to poll.
        state = "unavailable"
    return dict(forecast_state=state, prediction_source=source, airing_status=airing)


def add_covers(rows, *, preview=False):
    ids = list({r["anime_id"] for r in rows if r.get("anime_id") is not None})
    covers = {}
    if ids:
        with database(repo.db_path) as con:
            for start in range(0, len(ids), 900):
                batch = ids[start:start + 900]
                marks = ",".join("?" for _ in batch)
                covers.update((r["anime_id"], dict(r)) for r in con.execute(f"""
                    SELECT a.anime_id, a.cover_url, a.name_cn, a.airing_status, a.season,
                           a.bgm_id, a.mal_id, a.start_date, a.end_date,
                           l.status AS seq_status, l.s2_announce_date
                    FROM anime a LEFT JOIN sequel_label l USING(anime_id)
                    WHERE a.anime_id IN ({marks})""", batch))
    for row in rows:
        meta = covers.get(row.get("anime_id"), {})
        row["cover_url"], row["name_cn"] = meta.get("cover_url"), meta.get("name_cn")
        if "curve" in row:
            row.update(forecast_context(meta, row["curve"]))
    localize(rows, preview=preview)


def add_char_covers(rows, *, preview=False):
    ids = list({r["char_id"] for r in rows if r.get("char_id") is not None})
    covers = {}
    if ids:
        with database(repo.db_path) as con:
            for start in range(0, len(ids), 900):
                batch = ids[start:start + 900]
                marks = ",".join("?" for _ in batch)
                covers.update(con.execute(
                    f"SELECT char_id, cover_url FROM character WHERE char_id IN ({marks})", batch))
    for row in rows:
        row["cover_url"] = covers.get(row.get("char_id"))
    localize(rows, character=True, preview=preview)


def credits(con, aid):
    result = dict(producers=[dict(r) for r in con.execute("""
        SELECT p.name, l.role, p.category FROM anime_producer l JOIN producer p USING(producer_id)
        WHERE l.anime_id=? ORDER BY l.producer_id, l.role
    """, (aid,))])
    row = con.execute("""
        SELECT w.title, w.source_type AS sourceType, w.status, w.volumes, w.chapters,
               l.adapted_volume AS adaptedVolume
        FROM anime_source l JOIN source_work w USING(source_id)
        WHERE l.anime_id=? ORDER BY l.is_primary DESC, l.source_id LIMIT 1
    """, (aid,)).fetchone()
    if row:
        result["sourceWork"] = dict(row)
    return result


_ALLOWED_ALIASES = """
    SELECT a.entity_id, a.term, a.alias_id FROM alias a
    WHERE a.entity_type=:kind AND a.verdict='allow'
    AND NOT EXISTS (SELECT 1 FROM alias d WHERE d.entity_type=a.entity_type
        AND d.entity_id=a.entity_id AND d.term_norm=a.term_norm AND d.verdict='deny')
"""


def aliases_by_id(con, kind, ids):
    grouped = {str(ident): [] for ident in ids if ident is not None}
    if grouped:
        rows = con.execute(_ALLOWED_ALIASES + """
            AND a.entity_id IN (SELECT value FROM json_each(:ids)) ORDER BY a.alias_id
        """, {"kind": kind, "ids": json.dumps(list(grouped))})
        for row in rows:
            grouped[row["entity_id"]].append(row["term"])
    return grouped


def cast_by_anime(con, aids):
    groups = {aid: [] for aid in aids}
    if not groups:
        return groups
    for row in con.execute("""
        SELECT l.anime_id, c.*, l.bgm_relation AS role FROM appearance l JOIN character c USING(char_id)
        WHERE l.anime_id IN (SELECT value FROM json_each(?)) AND c.status='active'
        ORDER BY l.anime_id, c.char_id
    """, (json.dumps(list(groups)),)):
        person = record(row)
        groups[person.pop("anime_id")].append(person)
    names = aliases_by_id(con, "char", (p["char_id"] for people in groups.values() for p in people))
    for people in groups.values():
        for person in people:
            person["aliases"] = names[str(person["char_id"])]
        localize(people, character=True, preview=True)
    return groups


def cast(con, aid):
    return cast_by_anime(con, [aid])[aid]


@router.get("/anime/{bgm_id}")
def profile(bgm_id: int = Path(gt=0, lt=2**63), include: str = "", season: str = "",
            period: Literal["seasonal", "weekly"] = "seasonal"):
    key = season_key(season) if season else None
    row = repo.get_anime_detail(bgm_id)
    if not row:
        fail(404, "anime_not_found", "没有这部番")
    anime = localize([record(row)])[0]
    aid, bid, ip_id = anime["anime_id"], anime["bgm_id"], anime["ip_id"]
    with database(repo.db_path) as con:
        con.execute("BEGIN")
        meta = latest_curve_meta(con)
        release = con.execute("SELECT heat_date,heat_season,basis AS heat_basis,evidence_url AS heat_source "
                              "FROM heat_calendar WHERE anime_id=?", (aid,)).fetchone()
        if release:
            anime.update(dict(release))
        ip = con.execute("SELECT * FROM ip WHERE ip_id=?", (ip_id,)).fetchone()
        ip = record(ip) if ip else None
        if ip:
            ip.update(aliases=aliases_by_id(con, "ip", [ip_id])[ip_id], bili_heat=anime["bili_heat"],
                      pixiv_illusts=anime["pixiv_illusts"])
        related = credits(con, aid)
        anime["source_type"] = (anime["source_type_override"] or (ip or {}).get("source_type")
                                or related.get("sourceWork", {}).get("sourceType"))
        people = cast(con, aid)
        label = con.execute("SELECT status AS seq_status,s2_announce_date FROM sequel_label WHERE anime_id=?",
                            (aid,)).fetchone()
        snapshot = con.execute("""
            SELECT c.*, a.bgm_id FROM curve_snapshot c JOIN anime a USING(anime_id)
            WHERE c.as_of=? AND c.model_version=? AND c.anime_id=?
        """, (*meta, aid)).fetchone() if meta else None
        curve = record(snapshot) if snapshot else None
    ip_history = repo.get_ip_history(ip_id) if ip_id else []
    history = repo.get_anime_history(anime_id=aid)
    # A link from a board must read the anime and both character lists from the same run.
    if key or period == "weekly":
        key = key or current()
        board = repo.get_boards(key, period=period)
        rows = board["anime"] if board else []
        character_ranks = []
        if board:
            fields = ("char_id", "anime_id", "bgm_id", "char_raw", "anime_raw", "gender",
                      "rank", "season", "score", "flags", "top_videos")
            character_ranks = [{k: r[k] for k in fields} for kind in ("female", "male")
                               for r in board[kind] if r["anime_id"] == aid]
            character_ranks.sort(key=lambda r: r["rank"])
            add_char_covers(character_ranks)
    else:
        # A direct lookup retains the latest seasonal result and historical character bests.
        key = history[-1]["season"] if history else None
        board = repo.get_board(key) if key else None
        rows = board["rows"] if board else []
        character_ranks = localize(repo.get_anime_characters_in_boards(anime_id=aid), character=True)
    entry = next((r for r in rows if r["anime_id"] == aid), None)
    board_entry = None
    peers = []
    if entry:
        board_entry = dict(season=key, period=period, capturedAt=board["captured_at"],
                           rank=entry["rank"], score=entry["score"], flags=entry["flags"])
        peers = [record(r) for r in rows if r["anime_id"] != aid][:10]
        add_covers(peers, preview=True)
    elif not season and period == "seasonal":
        with database(repo.db_path) as con:
            peers = localize([record(r) for r in con.execute("""
                SELECT anime_id, bgm_id, name_cn, name_jp, studio, cover_url FROM anime
                WHERE season=? AND anime_id<>? ORDER BY bgm_id, anime_id LIMIT 10
            """, (anime["season"], aid))])
    detail = service.detail_payload(bid) if (bid and curve and "series" in include.split(",")) else None
    series = None
    context = forecast_context({**anime, **dict(label or {})}, curve)
    if detail and same_batch(detail, curve) and detail.get("series") is not None:
        series = dict(detail["series"])
        for key in ("today_day", "end_day", "announce_day", "start_date"):
            series[key] = detail.get(key, series.get(key))
    return dict(**context, anime=anime, ip=ip, characters=people, **related,
                heatHistory=[record(r) for r in history],
                ipHistory=[record(r) for r in ip_history],
                characterRanks=character_ranks,
                curve=curve, series=series, boardEntry=board_entry,
                topVideos=entry["top_videos"] if entry else [], peers=peers)


def matches(con, table, key, term, limit):
    kind, identity, fields = {
        "anime": ("anime", "anime_id", ("anime_id", "ip_id", "season", "cover_url", "name_en")),
        "ip": ("ip", "ip_id", ()),
        "character": ("char", "char_id", ("ip_id", "gender", "cover_url")),
    }[table]
    names = ["name_cn", "name_jp"]
    selected = [key, *names, *fields]
    calendar = ""
    if table == "anime":
        names.append("name_en")
        selected.append("heat_season")
        calendar = "LEFT JOIN heat_calendar USING(anime_id)"
    exact_name = " OR ".join(f"{name} = :q COLLATE NOCASE" for name in names)
    conditions = [f"CAST({key} AS TEXT)=:q"]
    conditions.extend(f"instr(lower({name}),lower(:q))" for name in names)
    conditions.append(f"CAST({identity} AS TEXT) IN (SELECT entity_id FROM allowed)")
    active = "status='active' AND" if table == "character" else ""
    rows = con.execute(f"""
        WITH allowed AS ({_ALLOWED_ALIASES} AND instr(lower(a.term),lower(:q)))
        SELECT {','.join(selected)} FROM "{table}" {calendar} WHERE {active} ({' OR '.join(conditions)})
        ORDER BY CASE
            WHEN CAST({key} AS TEXT)=:q THEN 0
            WHEN {exact_name} THEN 1
            WHEN CAST({identity} AS TEXT) IN (
                SELECT entity_id FROM allowed WHERE term = :q COLLATE NOCASE
            ) THEN 2
            ELSE 3 END, {key}, {identity} LIMIT :n
    """, {"q": term, "n": limit, "kind": kind})
    return [record(r) for r in rows]


@router.get("/search")
def search(q: str, limit: int = Query(12, ge=1, le=100)):
    if not q.strip():
        return dict(anime=[], ips=[], characters=[])
    with database(repo.db_path) as con:
        return dict(anime=localize(matches(con, "anime", "bgm_id", q.strip(), limit), preview=True),
                    ips=matches(con, "ip", "ip_id", q.strip(), limit),
                    characters=localize(matches(con, "character", "char_id", q.strip(), limit), character=True, preview=True))
