"""只对临时目录中的 v2 双库执行升级。"""
import sqlite3
from contextlib import closing, contextmanager

import pytest

from backend.db_v2.schema import (
    ANIME_V2_SCHEMA, INDEX_V2_SCHEMA, FACT_CHILDREN, INDEX_CHILDREN,
    _LEGACY_ANIME_SCHEMA, _LEGACY_INDEX_SCHEMA,
)
from backend.db_v2.upgrade_pk import main, upgrade_databases


@contextmanager
def connect(path):
    with closing(sqlite3.connect(path)) as con, con:
        con.execute("PRAGMA foreign_keys=ON")
        yield con


@pytest.fixture
def pair(tmp_path):
    anime, index = tmp_path / "anime.db", tmp_path / "heat_index.db"
    dates = [(5, None), (7, ""), (3, "2024-01-01"), (2, "2024-01-01"), (9, "2020-04-01")]
    with connect(anime) as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(_LEGACY_ANIME_SCHEMA)
        con.executescript("""
            INSERT INTO ip(ip_id,name_cn,updated_at) VALUES('x','x','now');
            INSERT INTO character(bgm_char_id,ip_id,updated_at) VALUES(10,'x','now');
            INSERT INTO source_work(source_id,title,source_type,verified_at)
                VALUES(1,'book','novel','now');
            INSERT INTO producer(producer_id,name) VALUES
                (1,'ＫＡＤＯＫＡＷＡ'),(2,'Aniplex'),(3,'AT-X'),(4,'Disney+'),(5,'Unknown');
            CREATE INDEX custom_date ON anime(start_date);
        """)
        for bgm, date in dates:
            con.execute("INSERT INTO anime(bgm_id,ip_id,start_date,updated_at) VALUES(?,'x',?,'now')",
                        (bgm, date))
            con.execute("INSERT INTO appearance VALUES(10,?,'lead')", (bgm,))
            con.execute("INSERT INTO anime_producer(bgm_id,producer_id,source,captured_at) "
                        "VALUES(?,1,'test','now')", (bgm,))
            con.execute("INSERT INTO anime_source(bgm_id,source_id,verified_at) VALUES(?,1,'now')",
                        (bgm,))
            con.execute("INSERT INTO sequel_label(bgm_id,status,updated_at) VALUES(?,'completed','now')",
                        (bgm,))
    with connect(index) as con:
        con.execute("PRAGMA journal_mode=WAL")
        # 榜单只保留本次迁移需要的关联列。三张 v2 快照沿用原始完整定义。
        for table in ("season_anime_rank", "season_char_rank", "curve_snapshot"):
            con.execute(f"CREATE TABLE {table}(bgm_id INTEGER, score REAL)")
            con.executemany(f"INSERT INTO {table} VALUES(?,1)", [(b,) for b, _ in dates])
        start = _LEGACY_INDEX_SCHEMA.index("CREATE TABLE IF NOT EXISTS anime_metric_snapshot")
        con.executescript(_LEGACY_INDEX_SCHEMA[start:])
        for bgm, _ in dates:
            con.execute("INSERT INTO anime_metric_snapshot(bgm_id,captured_at,source,quality) "
                        "VALUES(?,'now','test','ok')", (bgm,))
            con.execute("INSERT INTO anime_feature_snapshot(bgm_id,captured_at,quality) "
                        "VALUES(?,'now','ok')", (bgm,))
            con.execute("INSERT INTO source_snapshot(bgm_id,source_id,captured_at,quality) "
                        "VALUES(?,1,'now','ok')", (bgm,))
    return anime, index


def assert_aligned(pair, expected):
    with connect(pair[0]) as con:
        assert con.execute("SELECT anime_id,bgm_id FROM anime ORDER BY anime_id").fetchall() == expected
    for path, tables, parent in zip(pair, (FACT_CHILDREN, INDEX_CHILDREN), ("anime", "anime_identity")):
        with connect(path) as con:
            assert con.execute("PRAGMA foreign_key_check").fetchall() == []
            assert con.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert con.execute(f"SELECT anime_id,bgm_id FROM {parent} ORDER BY anime_id").fetchall() == expected
            for table in tables:
                assert con.execute(f"SELECT anime_id,bgm_id FROM {table} ORDER BY anime_id").fetchall() == [
                    row for row in expected if row[1] is not None]
                assert any(r[2:5] == (parent, "anime_id", "anime_id")
                           for r in con.execute(f"PRAGMA foreign_key_list({table})"))
                assert any(r[1] == f"ix_{table}_anime_id"
                           for r in con.execute(f"PRAGMA index_list({table})"))


INITIAL = [(1, 9), (2, 2), (3, 3), (4, 5), (5, 7)]


def test_upgrade_and_repeat(pair):
    upgrade_databases(*pair)
    assert_aligned(pair, INITIAL)
    with connect(pair[0]) as con:
        assert [r[0] for r in con.execute("SELECT category FROM producer ORDER BY producer_id")] == [
            "publisher", "investor", "broadcaster", "streaming", "other"]
        assert con.execute("SELECT DISTINCT is_split_cour,broadcast_slot FROM anime").fetchall() == [(0, None)]
        assert any(r[1] == "custom_date" for r in con.execute("PRAGMA index_list(anime)"))
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("UPDATE anime SET is_split_cour=2")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("UPDATE anime SET bgm_id=9 WHERE anime_id=2")
        con.execute("UPDATE producer SET category='publisher' WHERE producer_id=5")
        con.execute("UPDATE anime SET start_date='1999-01-01' WHERE bgm_id=7")
        con.execute("UPDATE appearance SET anime_id=NULL WHERE bgm_id=2")
    upgrade_databases(*pair)
    assert_aligned(pair, INITIAL)
    with connect(pair[0]) as con:
        assert con.execute("SELECT category FROM producer WHERE producer_id=5").fetchone() == ("publisher",)


def test_renumber_after_delete(pair):
    upgrade_databases(*pair)
    for path, tables in zip(pair, (FACT_CHILDREN, INDEX_CHILDREN)):
        with connect(path) as con:
            for table in tables:
                con.execute(f"DELETE FROM {table} WHERE bgm_id=2")
    with connect(pair[0]) as con:
        con.execute("DELETE FROM anime WHERE bgm_id=2")
        con.executemany("INSERT INTO anime(ip_id,start_date,updated_at) VALUES('x',?,'now')",
                        [("2010-01-01",), ("2023-01-01",)])
        assert con.execute("SELECT count(*) FROM anime WHERE bgm_id IS NULL AND mal_id IS NULL "
                           "AND anilist_id IS NULL").fetchone() == (2,)
    main(["--anime-db", str(pair[0]), "--index-db", str(pair[1]), "--in-place", "--renumber"])
    assert_aligned(pair, [(1, None), (2, 9), (3, None), (4, 3), (5, 5), (6, 7)])


def test_orphan_rolls_back_both_files(pair):
    with connect(pair[1]) as con:
        con.execute("INSERT INTO curve_snapshot VALUES(999,0)")
    with pytest.raises(sqlite3.IntegrityError, match="curve_snapshot"):
        upgrade_databases(*pair)
    for path, table in zip(pair, ("anime", "curve_snapshot")):
        with connect(path) as con:
            assert "anime_id" not in [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
            assert con.execute("PRAGMA journal_mode").fetchone() == ("wal",)


def test_renumber_preserves_id_only_history(pair):
    upgrade_databases(*pair)
    with connect(pair[0]) as con:
        con.execute("INSERT INTO anime(ip_id,start_date,updated_at) VALUES('x','2000-01-01','now')")
    upgrade_databases(*pair)
    with connect(pair[1]) as con:
        con.execute("INSERT INTO curve_snapshot(anime_id,score) VALUES(6,42)")
    upgrade_databases(*pair, renumber=True)
    with connect(pair[1]) as con:
        assert con.execute("SELECT anime_id,bgm_id FROM curve_snapshot WHERE score=42").fetchone() == (1, None)
    with connect(pair[0]) as con:
        assert con.execute("SELECT start_date FROM anime WHERE anime_id=1").fetchone() == ("2000-01-01",)


def test_mismatched_valid_ids_are_rejected(pair):
    upgrade_databases(*pair)
    with connect(pair[1]) as con:
        con.execute("UPDATE curve_snapshot SET anime_id=2 WHERE bgm_id=9")
    with pytest.raises(sqlite3.IntegrityError, match="curve_snapshot"):
        upgrade_databases(*pair, renumber=True)


def test_default_cli_creates_shadows(pair, capsys):
    main(["--anime-db", str(pair[0]), "--index-db", str(pair[1])])
    assert_aligned(capsys.readouterr().out.splitlines(), INITIAL)
    for path, table in zip(pair, ("anime", "curve_snapshot")):
        with connect(path) as con:
            assert "anime_id" not in [r[1] for r in con.execute(f"PRAGMA table_info({table})")]


def test_fresh_schemas():
    for schema, tables in ((ANIME_V2_SCHEMA, FACT_CHILDREN), (INDEX_V2_SCHEMA, INDEX_CHILDREN)):
        with connect(":memory:") as con:
            con.executescript(schema)
            for table in tables:
                assert "anime_id" in [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
