"""Read edition-level AniDB observations alongside this product's current roster.

Independent edition references can supplement the matching roster. They add no
points, aliases or voice credits. The knowledge cutoff applies to evidence only.
"""
import json
import re
from urllib.parse import urlsplit

from anidb.catalog import observations
from anidb.catalog.appearances import appearance_observations
from anidb.catalog.exception_notes import exception_notes
from backend.db_v2.catalog import is_v3
from backend.lib import timeutil

from .schema import ranking_inputs


# An independent edition credit can admit a candidate. A prior score or a BV
# returned by the engine cannot, on its own, put the character back in the pool.
_EDITION_EVIDENCE = {
    "subject_character", "cameo_with_audience", "edition_cast",
    "edition_cast_listing", "episode_cast_reference", "official_episode_recap",
    "compilation_cast_reference", "audience_cameo", "audience_reference",
    "edition_scene_reference", "episode_flashback_reference", "broadcaster_cast",
    "audience_ending_image", "community_background_or_imagined",
    "astronomy_club_notebook_attribution", "in_film_news_reference",
}


def _matches(record, person, scope="anime_edition"):
    value = record["value"]
    cid = value.get("char_id")
    return (type(cid) is int and person is not None and (person["is_popular"]
            or value.get("eligibility_scope") == "active_product_only")
            and record["item_key"] == str(cid)
            and value.get("scope") == scope
            and type(value.get("bgm_char_id")) is int
            and person["bgm_char_id"] == value["bgm_char_id"] > 0)


def _independent(record):
    value = record["value"]
    return (value.get("evidence_type") in _EDITION_EVIDENCE
            and value.get("relation") in {"主角", "配角", "客串", "闲角", "出演", "出场", "观众印象"}
            and "bilibili.com/" not in record["source_url"].lower())


def audience_video_keys(con, anime_ids):
    """Primary video citations only. A linked example on another source is contextual."""
    if not anime_ids or not is_v3(con):
        return set()
    keys = set()
    for record in appearance_observations(con, anime_ids):
        if record["field"] != "character_appearance_evidence":
            continue
        url = urlsplit(record["source_url"])
        if url.hostname not in {"www.bilibili.com", "bilibili.com", "m.bilibili.com"}:
            continue
        video = re.fullmatch(r"/video/(BV[0-9A-Za-z]{10})/?", url.path)
        cid = record["value"].get("char_id")
        if video and type(cid) is int and str(cid) == record["item_key"]:
            keys.add((record["anime_id"], cid, video[1]))
    return keys


def additional_cast(con, targets, existing, season, known_at):
    """Use direct evidence on the exact edition only. Never expand another IP."""
    if not targets or not is_v3(con):
        return
    people = {r["char_id"]: r for r in con.execute("""
        SELECT char_id,bgm_char_id,is_popular FROM character
        WHERE status='active'
    """)}
    cutoff = (known_at or timeutil.now()).astimezone(timeutil.TZ).date().isoformat()
    end_month = f"{season[:4]}-{int(season[5:]) + 2:02}"
    by_edition = {}
    for evidence in appearance_observations(con, targets, known_at=known_at):
        fields = by_edition.setdefault(evidence["anime_id"], {})
        fields.setdefault(evidence["field"], []).append(evidence)
    pairs = set()
    for aid, fields in by_edition.items():
        guests = {}
        for event in fields.get("character_appearance_event", ()):
            value = event["value"]
            cid = value.get("char_id")
            if (type(cid) is int and _matches(event, people.get(cid)) and event["event_date"]
                    and value.get("relation") == "客串" and value.get("date_scope") == "confirmed_episode_only"):
                day = event["event_date"]
                guests[cid] = min(day, guests.get(cid, day))
        for record in fields.get("character_appearance_evidence", ()):
            cid = record["value"].get("char_id")
            if (type(cid) is int and (aid, cid) not in existing
                    and _matches(record, people.get(cid)) and _independent(record)):
                # A later episode in a multi-quarter run cannot open an earlier window.
                if cid in guests and (guests[cid] > cutoff or guests[cid][:7] > end_month):
                    continue
                pairs.add((aid, cid))
    if not pairs:
        return
    # The original cast already chose each character's primary work and queries.
    # Never let a new cameo displace that anchor or undo a manual exclusion.
    yield from con.execute("""
        WITH extra AS (
            SELECT value->>0 AS anime_id, value->>1 AS char_id FROM json_each(?)
        )
        SELECT p.anime_id,c.*,s.screen_score FROM extra p
        JOIN character c ON c.char_id=p.char_id
        LEFT JOIN char_screen s ON s.season=? AND s.anime_id=p.anime_id AND s.char_id=p.char_id
        WHERE coalesce(s.decision,'keep') <> 'drop'
        ORDER BY s.decision IN ('keep','manual') DESC,s.screen_score DESC,p.anime_id,c.char_id
    """, (json.dumps(sorted(pairs)), season))


def review_appearances(anime_id, *, known_at=None, db_path=None):
    """Return the scoped roster plus observations, with no historical roster inference."""
    with ranking_inputs(db_path) as con:
        evidence = observations(con, anime_id=anime_id, known_at=known_at,
                                field="character_appearance_evidence")
        if not con.execute("SELECT 1 FROM anime WHERE anime_id=?", (anime_id,)).fetchone():
            return []
        people = {r["char_id"]: r for r in con.execute("""
            SELECT char_id,bgm_char_id,name_cn,is_popular
            FROM character WHERE status='active'
        """)}
        rows = {}

        def row(cid):
            return rows.setdefault(cid, {
                "anime_id": anime_id, "char_id": cid, "name": people[cid]["name_cn"],
                "catalogued": False, "catalog_relation": None, "evidence": [],
                "main_story": [], "events": [], "identity_limits": [], "notes": [],
            })

        for cid, relation in con.execute(
                "SELECT char_id,bgm_relation FROM appearance WHERE anime_id=?", (anime_id,)):
            if cid in people:
                row(cid).update(catalogued=True, catalog_relation=relation)
        for record in evidence:
            value = record["value"]
            cid = value.get("char_id")
            if type(cid) is not int or not _matches(record, people.get(cid)):
                continue
            ref = value.get("quarterly_reference", {})
            row(cid)["evidence"].append({
                "relation": value["relation"], "basis": value["evidence_type"],
                "independent": _independent(record), "grade": value.get("evidence_grade"),
                "run_id": value.get("run_id", ref.get("run_id")),
                "current_at_snapshot": value.get("current_at_snapshot"),
                "video_published_at": value.get("video_published_at", ref.get("video_published_at")),
                "source": record["source_url"], "observed_at": record["observed_at"],
                "loaded_at": record["loaded_at"], "event_date": record["event_date"],
                "published_at": record["published_at"],
                "season": value.get("season") or ref.get("season"),
                "video_url": ref.get("url") or (
                    "https://www.bilibili.com/video/" + value["bvid"] if value.get("bvid") else None),
            })
        for field, scope, column in (
            ("character_appearance_scope", "main_story_only", "main_story"),
            ("character_appearance_event", "anime_edition", "events"),
            ("character_identity_scope_evidence", "edition_identity_review", "identity_limits"),
        ):
            for record in observations(con, anime_id=anime_id, field=field, known_at=known_at):
                cid = record["value"].get("char_id")
                if type(cid) is int and cid in rows and _matches(record, people[cid], scope):
                    rows[cid][column].append({key: record[key] for key in (
                        "value", "event_date", "source_url", "published_at", "observed_at", "loaded_at")})
        if con.execute("SELECT 1 FROM main.sqlite_schema WHERE name='catalog_exception_note'").fetchone():
            for cid, entry in rows.items():
                if people[cid]["is_popular"]:
                    entry["notes"] = exception_notes(con, anime_id=anime_id, char_id=cid, known_at=known_at)
        return [rows[cid] for cid in sorted(rows)]


def main(argv=None):
    import argparse
    from datetime import datetime

    parser = argparse.ArgumentParser(description="只读核对单个动画版本的出场和观众印象，不写榜单。")
    parser.add_argument("anime_id", type=int, help="AniDB 动画版本编号")
    parser.add_argument("--char-id", type=int, help="仅查询指定角色")
    parser.add_argument("--known-at", type=datetime.fromisoformat,
                        help="证据的可见截止时刻，需带时区。正式出场与参榜范围仍取当前值。")
    args = parser.parse_args(argv)
    if args.anime_id <= 0 or (args.char_id is not None and args.char_id <= 0):
        parser.error("编号须为正整数")
    if args.known_at is not None and args.known_at.utcoffset() is None:
        parser.error("截止时刻缺少时区")
    rows = review_appearances(args.anime_id, known_at=args.known_at)
    if args.char_id is not None:
        rows = [r for r in rows if r["char_id"] == args.char_id]
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
