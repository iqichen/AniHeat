"""Read local BV metadata and retained ranking evidence. No network or write access."""
import argparse
import json
import re

from anidb.access import open_catalog
from backend.heat.appearance_review import audience_video_keys
from backend.heat.character import _OTHER_EDITION_VIDEOS, _UNRELATED_CHARACTER_VIDEOS
from backend.lib import timeutil


def review(db, bvid, *, current_only=False):
    """Internal review across product runs, including earlier versions by default."""
    if not re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid):
        raise ValueError("请输入完整的 BV 号")
    meta = db.execute("""
        SELECT bvid,title,author,mid,pubdate,observed_at,source FROM main.video WHERE bvid=?
    """, (bvid,)).fetchone()
    rows = [dict(r) for r in db.execute("""
        SELECT r.run_id,r.season,r.period_type,r.as_of AS evaluation_cutoff,
               r.created_at AS run_created_at,r.status,r.is_current,r.algorithm_version,
               e.entity_type,e.entity_id,e.anime_id,e.char_id,e.title AS entity_title,e.rank,
               v.position,v.title AS video_title,v.author,v.mid,v.play,v.pubdate,
               v.contribution,v.contrib_pct
        FROM heat.ranking_top_video v
        JOIN heat.ranking_run r USING(run_id)
        JOIN heat.ranking_entry e USING(run_id,entity_type,entity_id)
        WHERE v.bvid=? AND (?=0 OR (r.is_current=1 AND r.status='published'))
        ORDER BY r.run_id,v.entity_type,v.entity_id,v.position
    """, (bvid, int(current_only)))]
    cited = audience_video_keys(db, {r["anime_id"] for r in rows if r["anime_id"] and r["char_id"]})
    for row in rows:
        pair = (row["anime_id"], row["char_id"], bvid)
        row["published_at"] = timeutil.from_ts(row["pubdate"]).isoformat()
        row["same_primary_video_now"] = pair in cited
        row["current_character_exclusion"] = (row["char_id"], bvid) in _UNRELATED_CHARACTER_VIDEOS
        row["current_supplement_exclusion"] = pair in _OTHER_EDITION_VIDEOS
    return {"bvid": bvid, "catalog": dict(meta) if meta else None, "retained_entries": rows}


def main():
    parser = argparse.ArgumentParser(description="核对本地 BV 的版本、角色和榜单证据，不联网、不写库。")
    parser.add_argument("bvid", nargs="+")
    parser.add_argument("--current", action="store_true", help="只查现行已发布榜单")
    args = parser.parse_args()
    with open_catalog(heat=True) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        try:
            data = [review(db, bvid, current_only=args.current) for bvid in dict.fromkeys(args.bvid)]
        except ValueError as exc:
            parser.error(str(exc))
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
