import sqlite3
from contextlib import closing

from backend.db_v2.scope import apply_scope


def test_excluded_series_stay_out_of_catalog_and_rankings_without_deleting_history():
    with closing(sqlite3.connect(":memory:")) as con:
        con.executescript("""
            ATTACH ':memory:' AS heat;
            CREATE TABLE ip(ip_id TEXT PRIMARY KEY);
            INSERT INTO ip VALUES ('bgm:150955'), ('mal_60593'), ('other');
            CREATE TABLE anime AS SELECT rowid AS anime_id, ip_id, ip_id AS name_cn FROM ip;
            CREATE TABLE character AS SELECT rowid AS char_id, ip_id, ip_id AS name_cn,
                'M' AS gender, 'active' AS status FROM ip;
            CREATE TABLE heat.ranking_run(run_id,season,period_type,is_current,status);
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


def test_supplement_moves_existing_row_and_inserts_missing_character_in_season_only():
    with closing(sqlite3.connect(":memory:")) as con:
        con.executescript("""
            ATTACH ':memory:' AS heat;
            CREATE TABLE ip(ip_id TEXT PRIMARY KEY);
            INSERT INTO ip VALUES ('series');
            CREATE TABLE anime(anime_id,ip_id,name_cn);
            INSERT INTO anime VALUES (529,'series','东京喰种:re');
            CREATE TABLE character(char_id,ip_id,name_cn,gender,status);
            INSERT INTO character VALUES (11542,'series','金木研','M','active');
            CREATE TABLE heat.ranking_run(run_id,season,period_type,is_current,status);
            INSERT INTO heat.ranking_run VALUES (1,'2018-04','seasonal',1,'published'),
                (2,'2018-04','weekly',1,'published'), (3,'2018-04','seasonal',0,'published'),
                (4,'2018-04','seasonal',1,'draft');
            CREATE TABLE heat.ranking_entry(
                run_id,entity_type,entity_id TEXT,anime_id,char_id,ip_id,title,rank,score,season_pct,
                video_count,up_count,rank_delta,score_change_pct,flags_json);
            CREATE TABLE heat.ranking_top_video(run_id,entity_type,entity_id TEXT);
            INSERT INTO heat.ranking_top_video VALUES (1,'anime','529'), (2,'anime','529');
            INSERT INTO heat.ranking_entry(run_id,entity_type,entity_id,anime_id,rank,score)
                SELECT run_id,'anime','529',529,12,12 FROM heat.ranking_run;
        """)
        con.executemany("""
            INSERT INTO heat.ranking_entry(run_id,entity_type,entity_id,rank,score)
                VALUES(1,?,?,?,?)""", [(kind,i,i,100-i) for kind in ('anime','char_m','char_f')
                                        for i in range(1,12)])
        apply_scope(con)
        for kind,entity,count in [('anime','529',12), ('char_m','11542',12), ('char_f',None,11)]:
            rows = con.execute("""SELECT entity_id,rank,score,flags_json FROM ranking_entry
                WHERE run_id=1 AND entity_type=? ORDER BY rank""", (kind,)).fetchall()
            assert len(rows) == len(set(r[0] for r in rows)) == count
            assert [r[1] for r in rows] == list(range(1,count+1))
            if entity:
                assert rows[9] == (entity,10,None,'["BILI_BLOCKED"]')
                assert rows[10][:3] == ('10',11,90)
            else:
                assert rows[9][:3] == ('10',10,90)
        assert con.execute("SELECT count(*) FROM ranking_entry WHERE run_id<>1 AND score=12").fetchone()[0] == 3
        assert con.execute("SELECT run_id FROM ranking_top_video").fetchall() == [(2,)]
        assert con.execute("SELECT rank,score FROM heat.ranking_entry WHERE run_id=1 AND anime_id=529").fetchone() == (12,12)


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
