"""仅使用临时构造的 v1 双库。"""
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.db_v2.migrate import RULES, export_rules, migrate
from backend.db_v2.schema import open_anime, open_compat_ro, open_index
from backend.heat_index.schema import SCHEMA


class TestDbV2(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.paths = tuple(root / name for name in
                           ("anime.db", "heat_index.db", "anime_v2.db", "heat_index_v2.db"))
        self.src, self.old_hist, self.dst, self.hist = self.paths
        self.docs = {
            "tuning": {"说明": "保留", "name_rules": {"说明": "灰名单", "rules": {"番": [0, False]}}},
            "settled": {"restricted_ips": {"items": {"番": "a"}}, "empty": None},
            "ip_order": {"main_force": [1], "null": [2]},
        }
        for ns, filename in RULES.items():
            (root / filename).write_text(json.dumps(self.docs[ns], ensure_ascii=False), encoding="utf-8")
        with closing(sqlite3.connect(self.src)) as con:
            con.executescript("""
                CREATE TABLE ip(ip_id TEXT PRIMARY KEY,name_cn,aliases,source_type,
                                bili_heat,pixiv_illusts,pixiv_query,heat_updated_at);
                INSERT INTO ip VALUES('a','番','["番剧"]','漫画',0,120,'番','2025-01-02');
                CREATE TABLE anime(bgm_id INTEGER PRIMARY KEY,ip_id,mal_id,studio,tags,episodes,
                                   bgm_score,bgm_votes,start_date,end_date);
                INSERT INTO anime VALUES(1,'a',10,'主表','["奇幻"]',12,7.5,0,'2024-04-01',NULL);
                INSERT INTO anime VALUES(2,'a',NULL,NULL,NULL,0,NULL,NULL,NULL,NULL);
                INSERT INTO anime VALUES(3,'a',30,NULL,NULL,1,NULL,NULL,NULL,NULL);
                CREATE TABLE character(bgm_char_id INTEGER PRIMARY KEY,ip_id,name_cn,aliases,gender);
                INSERT INTO character VALUES(8,'a','甲','[]','male');
                CREATE TABLE appearance(bgm_char_id,bgm_id,role,PRIMARY KEY(bgm_char_id,bgm_id));
                INSERT INTO appearance VALUES(8,1,'主角');
                CREATE TABLE deleted_link(bgm_char_id,bgm_id,PRIMARY KEY(bgm_char_id,bgm_id));
                INSERT INTO deleted_link VALUES(9,99);
                CREATE TABLE model_train(bgm_id INTEGER PRIMARY KEY,studio,ip_id,mal_id,start_date,
                    end_date,s2_announce_date,anime_drive,bili_heat,pixiv_illusts,mal_score,mal_members,
                    source_type,streaming,tags,status,extra_v1);
                INSERT INTO model_train VALUES(1,'训练','a',NULL,'2024-04-01','2024-06-01',
                    '2025-01-01','SS',88,120,8.1,400,'小说','["平台"]','["喜剧"]','announced','补充');
                INSERT INTO model_train VALUES(2,NULL,'a',20,NULL,NULL,NULL,'C',NULL,NULL,NULL,0,
                    NULL,'旧平台',NULL,'excluded',NULL);
            """)
            self.training = con.execute("SELECT * FROM model_train ORDER BY bgm_id").fetchall()
            self.names = [x[1] for x in con.execute("PRAGMA table_info(model_train)")]
        with closing(sqlite3.connect(self.old_hist)) as con:
            con.executescript(SCHEMA + """
                INSERT INTO season_board(board_id,season,captured_at,source_hash,indexed_at)
                    VALUES(7,'2024-04','2024-05-01','hash','2024-05-02');
                INSERT INTO season_anime_rank VALUES(7,1,1,'a','番',100,1,'exact');
                INSERT INTO season_char_rank VALUES(7,'M',1,8,1,'a','甲','番',10,1,'exact');
                INSERT INTO curve_snapshot(as_of,model_version,bgm_id,p_total,announced)
                    VALUES('2024-05-01','v1',1,0.8,0);
            """)

    def test_round_trip(self):
        before = [p.read_bytes() for p in self.paths[:2]]
        migrate(*self.paths)
        self.assertEqual(before, [p.read_bytes() for p in self.paths[:2]])
        with open_compat_ro(self.dst, self.hist) as con:
            for schema, expected in (
                ("main", "ip anime character appearance deleted_link producer anime_producer "
                         "source_work anime_source sequel_label rule_entry migration_conflict"),
                ("hist", "season_board season_anime_rank season_char_rank curve_snapshot "
                         "anime_metric_snapshot ip_metric_snapshot anime_feature_snapshot source_snapshot"),
            ):
                tables = {r[0] for r in con.execute(
                    f"SELECT name FROM {schema}.sqlite_master WHERE type='table'")}
                self.assertTrue(set(expected.split()) <= tables)
                self.assertEqual(con.execute(f"PRAGMA {schema}.foreign_key_check").fetchall(), [])
                self.assertEqual(con.execute(f"PRAGMA {schema}.integrity_check").fetchone()[0], "ok")
                self.assertEqual(con.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0], "wal")
            self.assertEqual(con.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(con.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
            result = con.execute("SELECT * FROM model_train ORDER BY bgm_id")
            self.assertEqual([d[0] for d in result.description], self.names)
            self.assertEqual([tuple(r) for r in result], self.training)
            for ns, doc in self.docs.items():
                exported = export_rules(con, ns)
                self.assertEqual(list(exported.items()), list(doc.items()))
            audit = {r["field_name"]: tuple(r)[1:] for r in con.execute(
                "SELECT field_name,value_master,value_training,chosen_value "
                "FROM migration_conflict WHERE entity_key='1'")}
            self.assertEqual(audit["studio"], ("主表", "训练", "主表"))
            self.assertEqual(audit["mal_id"], ("10", None, "10"))
            self.assertEqual(audit["end_date"], (None, "2024-06-01", "2024-06-01"))
            self.assertIn("tags", audit)
            self.assertEqual(tuple(con.execute(
                "SELECT bili_heat,pixiv_illusts,heat_updated_at FROM ip_compat").fetchone()),
                (0, 120, "2025-01-02"))
            self.assertEqual(tuple(con.execute(
                "SELECT bgm_score,bgm_votes,mal_score,mal_members,anime_drive,source_type "
                "FROM anime_compat WHERE bgm_id=1").fetchone()), (7.5, 0, 8.1, 400, "SS", "小说"))
            self.assertEqual(con.execute(
                "SELECT count(*) FROM hist.anime_metric_snapshot WHERE quality='legacy'").fetchone()[0], 3)
            self.assertEqual(con.execute("SELECT title_raw FROM hist.current_anime_rank").fetchone()[0], "番")
            self.assertEqual(con.execute("SELECT char_raw FROM hist.current_char_rank").fetchone()[0], "甲")
            self.assertEqual(con.execute("SELECT p_total FROM hist.curve_snapshot").fetchone()[0], 0.8)
            self.assertEqual(con.execute("SELECT role FROM appearance").fetchone()[0], "主角")
            self.assertEqual(con.execute("SELECT bgm_id FROM deleted_link").fetchone()[0], 99)
            for table in ("anime", "hist.season_board"):
                with self.assertRaises(sqlite3.OperationalError):
                    con.execute(f"DELETE FROM {table}")

    def test_constraints_and_recent_metrics(self):
        migrate(*self.paths)
        with open_anime(self.dst) as con:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("INSERT INTO appearance(bgm_char_id,bgm_id,role) VALUES(999,1,'主角')")
            con.executemany("INSERT INTO source_work(source_id,title,source_type,verified_at) "
                            "VALUES(?,'原作','漫画','t')", [(1,), (2,)])
            con.execute("INSERT INTO anime_source(bgm_id,source_id,verified_at) VALUES(1,1,'t')")
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("INSERT INTO anime_source(bgm_id,source_id,verified_at) VALUES(1,2,'t')")
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("INSERT INTO rule_entry(namespace,rule_key,revision,payload,updated_at) "
                            "VALUES('tuning','name_rules',2,'{}','t')")
        with open_index(self.hist) as con:
            con.execute("INSERT INTO anime_metric_snapshot(bgm_id,source,captured_at,bgm_votes,quality) "
                        "VALUES(1,'bgm','9999-01-01',42,'verified')")
        with open_compat_ro(self.dst, self.hist) as con:
            self.assertEqual(tuple(con.execute(
                "SELECT bgm_votes,mal_members FROM anime_compat WHERE bgm_id=1").fetchone()), (42, 400))

    def test_destination_protection(self):
        with self.assertRaises(FileExistsError):
            migrate(self.src, self.old_hist, self.src, self.hist)
        self.hist.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            migrate(*self.paths)
        self.assertEqual(self.hist.read_bytes(), b"keep")
        self.assertFalse(self.dst.exists())

    def test_failed_migration_is_not_published(self):
        with closing(sqlite3.connect(self.src)) as con:
            con.executescript("INSERT INTO appearance VALUES(999,1,'配角');")
        with self.assertRaises(sqlite3.IntegrityError):
            migrate(*self.paths)
        self.assertFalse(self.dst.exists())
        self.assertFalse(self.hist.exists())
