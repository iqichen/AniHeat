import sqlite3
from contextlib import closing

from backend.db_v2.scope import apply_scope


def test_excluded_series_stay_out_of_catalog_and_rankings_without_deleting_history():
    with closing(sqlite3.connect(":memory:")) as con:
        con.executescript("""
            ATTACH ':memory:' AS heat;
            CREATE TABLE ip(ip_id TEXT PRIMARY KEY);
            INSERT INTO ip VALUES ('bgm:150955'), ('mal_60593'), ('other');
            CREATE TABLE anime AS SELECT rowid AS anime_id, ip_id FROM ip;
            CREATE TABLE character AS SELECT rowid AS char_id, ip_id FROM ip;
            CREATE TABLE heat.ranking_entry(
                run_id,entity_type,entity_id,anime_id,char_id,ip_id,title,rank,score,season_pct,
                video_count,up_count,rank_delta,score_change_pct,flags_json);
            INSERT INTO heat.ranking_entry(run_id,entity_type,ip_id,rank)
                VALUES (1,'anime','bgm:150955',1), (1,'anime','other',2),
                       (1,'char_m','other',1), (1,'char_m','mal_60593',2),
                       (1,'char_m','other',3), (2,'char_m','other',1);
        """)
        apply_scope(con)
        con.execute("BEGIN")
        for table in ("ip", "anime", "character"):
            assert con.execute(f"SELECT ip_id FROM {table}").fetchall() == [("other",)]
        assert con.execute("SELECT run_id,entity_type,rank FROM ranking_entry ORDER BY 1,2,3").fetchall() == [
            (1, "anime", 1), (1, "char_m", 1), (1, "char_m", 2), (2, "char_m", 1)]
        assert con.execute("SELECT count(*) FROM heat.ranking_entry").fetchone()[0] == 6


def test_reimport_cannot_restore_excluded_series_or_bypass_the_roster():
    with closing(sqlite3.connect(":memory:")) as con:
        con.executescript("""
            ATTACH ':memory:' AS heat;
            CREATE TABLE ip(ip_id TEXT PRIMARY KEY);
            INSERT INTO ip VALUES ('bgm:150955'), ('mal_60593'), ('other'), ('ineligible');
            CREATE TABLE anime AS SELECT rowid AS anime_id, ip_id FROM ip;
            CREATE TABLE character AS SELECT rowid AS char_id, ip_id FROM ip;
            CREATE TABLE heat.eligible_anime AS SELECT anime_id FROM anime WHERE anime_id < 4;
            CREATE TABLE heat.eligible_character AS SELECT char_id FROM character WHERE char_id < 4;
        """)
        apply_scope(con, ranking_inputs=True)
        for table in ("anime", "character"):
            assert con.execute(f"SELECT ip_id FROM {table}").fetchall() == [("other",)]
