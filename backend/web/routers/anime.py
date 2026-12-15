from __future__ import annotations

from fastapi import APIRouter, Query, Path

from kizashi.inference.service import service

from ..shared import database, fail, record, repo

router = APIRouter(prefix="/api")


def add_covers(rows):
    ids = list({r["anime_id"] for r in rows if r.get("anime_id") is not None})
    covers = {}
    if ids:
        with database(repo.anime_db) as con:
            for start in range(0, len(ids), 900):
                batch = ids[start:start + 900]
                marks = ",".join("?" for _ in batch)
                covers.update(con.execute(
                    f"SELECT anime_id, NULLIF(trim(cover_url),'') FROM anime WHERE anime_id IN ({marks})",
                    batch))
    for row in rows:
        row["cover_url"] = covers.get(row.get("anime_id"))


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


def aliases(con, kind, ident):
    rows = con.execute(_ALLOWED_ALIASES + " AND a.entity_id=:id ORDER BY a.alias_id",
                       {"kind": kind, "id": str(ident)})
    return [r["term"] for r in rows]


def cast(con, aid):
    people = [record(r) for r in con.execute("""
        SELECT c.*, l.bgm_relation AS role FROM appearance l JOIN character c USING(char_id)
        WHERE l.anime_id=? AND c.status='active' ORDER BY c.char_id
    """, (aid,))]
    for person in people:
        person["aliases"] = aliases(con, "char", person["char_id"])
    return people


@router.get("/anime/{bgm_id}")
def profile(bgm_id: int = Path(gt=0, lt=2**63), include: str = ""):
    row = repo.get_anime_detail(bgm_id)
    if not row:
        fail(404, "anime_not_found", "没有这部番")
    anime = record(row)
    aid, bid, ip_id = anime["anime_id"], anime["bgm_id"], anime["ip_id"]
    meta = repo.get_latest_curve_meta()
    with database(repo.anime_db) as con:
        ip = con.execute("SELECT * FROM ip WHERE ip_id=?", (ip_id,)).fetchone()
        ip = record(ip) if ip else None
        if ip:
            ip.update(aliases=aliases(con, "ip", ip_id), bili_heat=anime["bili_heat"],
                      pixiv_illusts=anime["pixiv_illusts"])
        related = credits(con, aid)
        anime["source_type"] = (anime["source_type_override"] or (ip or {}).get("source_type")
                                or related.get("sourceWork", {}).get("sourceType"))
        people = cast(con, aid)
        peers = [record(r) for r in con.execute("""
            SELECT anime_id, bgm_id, name_cn, name_jp, studio FROM anime
            WHERE season=? AND anime_id<>? ORDER BY bgm_id, anime_id LIMIT 10
        """, (anime["season"], aid))]
        snapshot = con.execute("""
            SELECT c.*, a.bgm_id FROM curve_snapshot c JOIN anime a USING(anime_id)
            WHERE c.as_of=? AND c.model_version=? AND c.anime_id=?
        """, (*meta, aid)).fetchone() if meta else None
        curve = record(snapshot) if snapshot else None
    ip_history = repo.get_ip_history(ip_id) if ip_id else []
    history = repo.get_anime_history(bid) if bid else [r for r in ip_history if r["anime_id"] == aid]
    if history:
        board = repo.get_board(history[-1]["season"])
        if board:
            peers = [record(r) for r in board["rows"] if r["anime_id"] != aid][:10]
    detail = service.detail_payload(bid) if (bid and "series" in include.split(",")) else None
    return dict(anime=anime, ip=ip, characters=people, **related,
                heatHistory=[record(r) for r in history],
                ipHistory=[record(r) for r in ip_history],
                characterRanks=repo.get_anime_characters_in_boards(bid) if bid else [],
                curve=curve, series=detail["series"] if detail else None, peers=peers)


def matches(con, table, key, term, limit):
    kind, identity, fields = {
        "anime": ("anime", "anime_id", ("anime_id", "ip_id", "season", "cover_url", "name_en")),
        "ip": ("ip", "ip_id", ()),
        "character": ("char", "char_id", ("ip_id", "gender")),
    }[table]
    names = ["name_cn", "name_jp"]
    selected = [key, *names, *fields]
    if table == "anime":
        names.append("name_en")
    conditions = [f"CAST({key} AS TEXT)=:q"]
    conditions.extend(f"instr(lower({name}),lower(:q))" for name in names)
    conditions.append(f"CAST({identity} AS TEXT) IN (SELECT entity_id FROM allowed)")
    active = "status='active' AND" if table == "character" else ""
    rows = con.execute(f"""
        WITH allowed AS ({_ALLOWED_ALIASES} AND instr(lower(a.term),lower(:q)))
        SELECT {','.join(selected)} FROM "{table}" WHERE {active} ({' OR '.join(conditions)})
        ORDER BY (CAST({key} AS TEXT)=:q) DESC, {key}, {identity} LIMIT :n
    """, {"q": term, "n": limit, "kind": kind})
    return [record(r) for r in rows]


@router.get("/search")
def search(q: str, limit: int = Query(12, ge=1, le=100)):
    if not q.strip():
        return dict(anime=[], ips=[], characters=[])
    with database(repo.anime_db) as con:
        return dict(anime=matches(con, "anime", "bgm_id", q.strip(), limit),
                    ips=matches(con, "ip", "ip_id", q.strip(), limit),
                    characters=matches(con, "character", "char_id", q.strip(), limit))
