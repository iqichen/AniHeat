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
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GAPS_PATH = ROOT / "cache" / "reports" / "audit_2016_2026_gaps.json"
VER_PATH = ROOT / "cache" / "reports" / "grok_39_gaps_verified.json"


def _season_str(sd: dict, eps: int | None = None) -> tuple[str | None, str | None, str | None]:
    yr = sd.get("year")
    mo = sd.get("month")
    if not yr:
        return None, None, None
    m = int(mo or 1)
    q = 1 if m <= 3 else 4 if m <= 6 else 7 if m <= 9 else 10
    start = datetime.date(int(yr), m, 1)
    days = max(42, min(365, int((eps or 12) * 7)))
    end = start + datetime.timedelta(days=days)
    return f"{yr}-{q:02d}", start.isoformat(), end.isoformat()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--anime-db", default="data/anime.db")
    p.add_argument("--include-non-jp-game-ip", action="store_true",
                   help="Set in_kizashi=1 for CN/KR mobile game IPs adapted in Japan (Arknights, Blue Archive, Azur Lane, etc.)")
    args = p.parse_args(argv)

    gaps = {m["idMal"]: m for m in json.loads(GAPS_PATH.read_text(encoding="utf-8")) if m.get("idMal")}
    ver = json.loads(VER_PATH.read_text(encoding="utf-8"))
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    con = sqlite3.connect(args.anime_db)
    con.row_factory = sqlite3.Row
    cols = {r[1] for r in con.execute("PRAGMA table_info(anime)")}
    if "in_kizashi" not in cols:
        raise RuntimeError("请先运行: python -m backend.db_v2.upgrade_v21 --anime-db data/anime.db")

    existing_mal = {int(r[0]) for r in con.execute("SELECT mal_id FROM anime WHERE mal_id IS NOT NULL")}
    next_aid = (con.execute("SELECT MAX(anime_id) FROM anime").fetchone()[0] or 0) + 1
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
        season, start_date, end_date = _season_str(g.get("startDate") or {}, g.get("episodes"))
        eps = g.get("episodes")
        ip_id = f"mal_{mal_id}"

        con.execute(
            "INSERT OR IGNORE INTO ip (ip_id, name_cn, name_jp, aliases, source_type, updated_at) VALUES (?, ?, ?, '[]', NULL, ?)",
            (ip_id, name_jp, name_jp, now),
        )
        con.execute(
            """INSERT INTO anime (
                anime_id, bgm_id, ip_id, ip_order, mal_id, anilist_id,
                name_cn, name_jp, name_en, season, start_date, end_date, episodes, type,
                story_open, in_kizashi, exclude_reason, updated_at
            ) VALUES (?, NULL, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'TV', ?, ?, ?, ?)""",
            (
                next_aid, ip_id, mal_id, g.get("id"),
                name_jp, name_jp, name_en, season, start_date, end_date, eps,
                item.get("story_open"), in_kiz, reason, now,
            ),
        )
        status = "sequel" if item.get("announced") else ("excluded" if not in_kiz else "unannounced")
        con.execute(
            """INSERT INTO sequel_label (anime_id, bgm_id, status, s2_announce_date, exclusion_reason, updated_at)
               VALUES (?, NULL, ?, ?, ?, ?)""",
            (next_aid, status, item.get("s2_announce_date"), reason, now),
        )
        next_aid += 1
        inserted += 1

    con.commit()
    print(f"Inserted {inserted} gap shows into {args.anime_db} (skipped {skipped} already present).")
    print("Current in_kizashi summary:", con.execute(
        "SELECT in_kizashi, exclude_reason, COUNT(*) FROM anime GROUP BY in_kizashi, exclude_reason ORDER BY in_kizashi DESC, COUNT(*) DESC"
    ).fetchall())


if __name__ == "__main__":
    main()
