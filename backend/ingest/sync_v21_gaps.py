"""Idempotently ingest Grok-verified 2016-2026 JP TV S1 gap shows into v2.1 anime.db.

Reads:
  - cache/reports/audit_2016_2026_gaps.json
  - cache/reports/grok_39_gaps_verified.json

Usage:
  python -m backend.ingest.sync_v21_gaps --anime-db data/anime.db
"""
from __future__ import annotations

import argparse
import datetime
import json
from pathlib import Path

from backend.db_v2.v2_schema import open_v2
from backend.lib.db import ANIME_DB

ROOT = Path(__file__).resolve().parents[2]
GAPS_PATH = ROOT / "cache" / "reports" / "audit_2016_2026_gaps.json"
VER_PATH = ROOT / "cache" / "reports" / "grok_39_gaps_verified.json"


def _exact_date(parts):
    try:
        return datetime.date(*(int(parts[k]) for k in ("year", "month", "day"))).isoformat()
    except (KeyError, TypeError, ValueError):
        return None


def _season_str(sd, ed):
    # Never infer an ending from the episode count or a nominal weekly schedule.
    year, month = sd.get("year"), sd.get("month")
    season = None
    if year and month and 1 <= int(month) <= 12:
        season = f"{year}-{(int(month) - 1) // 3 * 3 + 1:02d}"
    return season, _exact_date(sd), _exact_date(ed)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--anime-db", default=ANIME_DB)
    p.add_argument("--include-non-jp-game-ip", action="store_true",
                   help="Set in_kizashi=1 for CN/KR mobile game IPs adapted in Japan (Arknights, Blue Archive, Azur Lane, etc.)")
    args = p.parse_args(argv)

    gaps = {m["idMal"]: m for m in json.loads(GAPS_PATH.read_text(encoding="utf-8")) if m.get("idMal")}
    ver = json.loads(VER_PATH.read_text(encoding="utf-8"))
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    with open_v2(args.anime_db) as con:
        con.execute("BEGIN IMMEDIATE")
        _insert_gaps(con, args, gaps, ver, now)


def _insert_gaps(con, args, gaps, ver, now):
    existing_mal = {int(r[0]) for r in con.execute("SELECT mal_id FROM anime WHERE mal_id IS NOT NULL")}
    inserted, skipped = 0, 0

    for item in ver:
        mal_id = item.get("mal_id")
        if not mal_id or mal_id in existing_mal or mal_id not in gaps:
            skipped += 1
            continue
        g = gaps[mal_id]
        in_kiz = int(item.get("in_kizashi") or 0)
        reason = item.get("exclude_reason")
        if args.include_non_jp_game_ip and reason == "non_jp_ip" and mal_id in (38328, 50205, 54309, 46604, 40075):
            in_kiz, reason = 1, None

        title = g.get("title") or {}
        name_jp = title.get("native") or title.get("romaji") or f"MAL-{mal_id}"
        name_en = title.get("romaji") or name_jp
        season, start_date, end_date = _season_str(g.get("startDate") or {}, g.get("endDate") or {})
        eps = g.get("episodes")
        ip_id = f"mal_{mal_id}"

        con.execute(
            "INSERT OR IGNORE INTO ip (ip_id, name_cn, name_jp, source_type, updated_at) VALUES (?, ?, ?, NULL, ?)",
            (ip_id, name_jp, name_jp, now),
        )
        cursor = con.execute(
            """INSERT INTO anime (
                ip_id, ip_order, mal_id, anilist_id,
                name_cn, name_jp, name_en, season, start_date, end_date, episodes, type,
                story_open, in_kizashi, exclude_reason, updated_at
            ) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'TV', ?, ?, ?, ?)""",
            (
                ip_id, mal_id, g.get("id"),
                name_jp, name_jp, name_en, season, start_date, end_date, eps,
                item.get("story_open"), in_kiz, reason, now,
            ),
        )
        status = "sequel" if item.get("announced") else ("excluded" if not in_kiz else "unannounced")
        con.execute(
            """INSERT INTO sequel_label (anime_id, status, s2_announce_date, exclusion_reason, updated_at)
               VALUES (?, ?, ?, ?, ?)""",
            (cursor.lastrowid, status, item.get("s2_announce_date"), reason, now),
        )
        existing_mal.add(mal_id)
        inserted += 1

    con.commit()
    print(f"Inserted {inserted} gap shows into {args.anime_db} (skipped {skipped} already present).")
    print("Current in_kizashi summary:", [tuple(row) for row in con.execute(
        "SELECT in_kizashi, exclude_reason, COUNT(*) FROM anime GROUP BY in_kizashi, exclude_reason ORDER BY in_kizashi DESC, COUNT(*) DESC"
    )])


if __name__ == "__main__":
    main()
