"""原地升级 AniHeat v2.1，每次执行都按当前标签回填入训标记。"""
from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path


def _backfill(con):
    anime = {r[1] for r in con.execute("PRAGMA table_info(anime)")}
    labels = {r[1] for r in con.execute("PRAGMA table_info(sequel_label)")}
    keys = [key for key in ("anime_id", "bgm_id") if key in anime and key in labels]
    if not keys:
        raise ValueError("anime 与 sequel_label 缺少共有的 anime_id 或 bgm_id")
    match = " OR ".join(f"l.{key} = a.{key}" for key in keys)

    if "in_kizashi" not in anime:
        con.execute("ALTER TABLE anime ADD COLUMN in_kizashi INTEGER NOT NULL DEFAULT 0")
    if "exclude_reason" not in anime:
        con.execute("ALTER TABLE anime ADD COLUMN exclude_reason TEXT")

    # 先标记早期作品。excluded 的明确原因优先，completed 保留已有原因。
    con.execute("""
        UPDATE anime SET in_kizashi = 0,
            exclude_reason = COALESCE(exclude_reason, 'pre_2016')
        WHERE start_date < '2016-01-01'
    """)
    con.execute(f"""
        UPDATE anime AS a SET in_kizashi = 1, exclude_reason = NULL
        FROM sequel_label AS l
        WHERE ({match}) AND a.start_date >= '2016-01-01'
          AND l.status IN ('sequel', 'announced', 'unannounced')
    """)
    con.execute(f"""
        UPDATE anime AS a SET in_kizashi = 0,
            exclude_reason = COALESCE(a.exclude_reason, 'completed')
        FROM sequel_label AS l WHERE ({match}) AND l.status = 'completed'
    """)
    con.execute(f"""
        UPDATE anime AS a SET in_kizashi = 0,
            exclude_reason = COALESCE(l.exclusion_reason, 'excluded')
        FROM sequel_label AS l WHERE ({match}) AND l.status = 'excluded'
    """)
    con.execute(f"""
        UPDATE anime AS a SET in_kizashi = 0,
            exclude_reason = COALESCE(a.exclude_reason, CASE
                WHEN a.type = '剧场版' THEN 'movie'
                WHEN a.ip_order > 1 THEN 'not_s1'
                ELSE 'display_only' END)
        WHERE a.start_date >= '2016-01-01'
          AND NOT EXISTS (SELECT 1 FROM sequel_label AS l WHERE {match})
    """)


def upgrade_database(anime_db):
    uri = Path(anime_db).resolve(strict=True).as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        _backfill(con)
        summary = con.execute("""
            SELECT in_kizashi, exclude_reason, COUNT(*) FROM anime
            GROUP BY in_kizashi, exclude_reason ORDER BY in_kizashi DESC, exclude_reason
        """).fetchall()
    print("in_kizashi\texclude_reason\tcount")
    for flag, reason, count in summary:
        print(flag, "NULL" if reason is None else reason, count, sep="\t")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--anime-db", type=Path, default=Path("data/anime.db"))
    upgrade_database(parser.parse_args(argv).anime_db)


if __name__ == "__main__":
    main()
