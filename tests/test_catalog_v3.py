"""AniDB V3 with the real HeatStore, scorer, repository and ASGI application."""
from contextlib import closing
from pathlib import Path
import sqlite3

from anidb.catalog.fixture import create_fixture
from fastapi.testclient import TestClient
import pytest

from backend.db_v2.catalog import is_v3, resolve_ids
from backend.db_v2.v2_schema import open_v2
from backend.heat import HeatStore, init_v2_schema
from backend.heat.character import CharacterHeatEngine
from backend.heat.models import BoardResult, ScoredEntry
from backend.heat.schema import ranking_inputs, read_only
from backend.lib import db
from backend.web.app import create_app
from backend.web.shared import repo
from scripts.maintenance.health_check import _heat_reference_errors


def _seed(path, sql):
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as con:
        con.executescript(sql)


def test_reader_uses_only_the_configured_files_and_pins_a_snapshot(split_catalog):
    paths = split_catalog
    with read_only() as con:
        assert db.is_v2(con) and is_v3(con)
        assert {name: Path(path) for _, name, path in con.execute("PRAGMA database_list") if path} == {
            "main": paths.catalog, "heat": paths.heat, "echo": paths.echo}
        assert con.in_transaction
        assert resolve_ids(con, "anime", "mal", 701) == [1, 2]
        assert resolve_ids(con, "anime", "anilist", 802) == [2]
        assert resolve_ids(con, "anime", "bili_season", 901) == [1]
        assert resolve_ids(con, "character", "bgm", 212) == [12]
        assert resolve_ids(con, "character", "bgm", 213) == [13]
        assert resolve_ids(con, "anime", "bgm", 213) == []
        with pytest.raises(ValueError):
            resolve_ids(con, "character", "mal", 701)
        with pytest.raises(ValueError):
            resolve_ids(con, "anime", "bgm", True)
        for table in ("main.anime", "heat.ranking_run", "echo.curve_snapshot"):
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                con.execute(f"DELETE FROM {table} WHERE 0")
        _seed(paths.catalog, "UPDATE anime SET mal_id=NULL WHERE anime_id=2")
        assert resolve_ids(con, "anime", "mal", 701) == [1, 2]
    with ranking_inputs() as con:
        assert resolve_ids(con, "anime", "mal", 701) == [1]
        assert "echo" not in {r[1] for r in con.execute("PRAGMA database_list")}


@pytest.mark.parametrize("change", [
    "UPDATE catalog_revision SET revision=4 WHERE component='reader'",
    "DELETE FROM catalog_revision WHERE component='reader'",
    "DROP VIEW catalog_anime",
    "UPDATE schema_meta SET value='3' WHERE key='schema_version'",
])
def test_broken_catalog_never_downgrades_or_initializes(split_catalog, change):
    _seed(split_catalog.catalog, change)
    with pytest.raises(ValueError):
        init_v2_schema()
    with closing(sqlite3.connect(split_catalog.catalog)) as con:
        assert not con.execute("SELECT 1 FROM sqlite_schema WHERE name='ranking_run'").fetchone()


def test_unconfigured_split_copy_stays_isolated(tmp_path):
    paths = create_fixture(tmp_path / "other")
    with open_v2(paths.catalog, readonly=True) as con:
        assert is_v3(con)
        assert {name for _, name, path in con.execute("PRAGMA database_list") if path} == {"main"}
    with pytest.raises(sqlite3.OperationalError, match="ranking_run"):
        init_v2_schema(paths.catalog)
    with closing(sqlite3.connect(paths.catalog)) as con:
        assert not con.execute("SELECT 1 FROM sqlite_schema WHERE name='ranking_run'").fetchone()


def test_health_check_detects_cross_file_orphans_in_unfiltered_catalog(split_catalog):
    with open_v2(split_catalog.catalog, readonly=True) as con:
        assert not list(_heat_reference_errors(con))
    _seed(split_catalog.heat, """
        INSERT INTO eligible_anime VALUES (404);
        INSERT INTO eligible_character VALUES (405);
        INSERT INTO ip_heat(ip_id,captured_at,source,bili_heat,quality)
          VALUES ('missing','2025-04-06T12:00:00Z','bili_v2',0,'measured');
    """)
    with open_v2(split_catalog.catalog, readonly=True) as con:
        assert [line.split()[0] for line in _heat_reference_errors(con)] == [
            "heat.eligible_anime", "heat.eligible_character", "heat.ip_heat"]


def test_cast_and_aliases_are_scoped_by_edition_and_visibility(split_catalog, monkeypatch):
    _seed(split_catalog.catalog, """
        INSERT INTO anime_features(anime_id,search_aliases) VALUES (1,'["展示译名"]');
        INSERT INTO anime(anime_id,bgm_id,name_cn) VALUES (101,333,'本地编号冲突');
        INSERT INTO voice_credit(anime_id,char_id,language,bgm_person_id,anilist_staff_id,name,
                                 evidence_url,evidence_type,source_date)
            VALUES (1,11,'zh',312,412,'另一声优','https://example.invalid','fixture','2024-01-05');
        INSERT INTO source_work(source_id,title,source_type,volumes) VALUES (1,'原作','漫画',12);
        INSERT INTO anime_source(anime_id,source_id,adapted_volume) VALUES (1,1,2),(2,1,5);
    """)
    with read_only() as con:
        cast = con.execute("""
            SELECT a.anime_id, a.bgm_relation, v.language, v.bgm_person_id
            FROM appearance a LEFT JOIN voice_credit v USING(anime_id,char_id)
            WHERE a.char_id=11 ORDER BY 1,3
        """)
        assert list(map(tuple, cast)) == [
            (1, "主角", "ja", 311), (1, "主角", "zh", 312), (2, "配角", None, None)]
    store = HeatStore()
    assert store.load_ip_target(101, by="anime_id") is None
    target = store.load_ip_target(101, by="bgm_id")
    assert target.anime_id == 1 and "样例首季" in target.search_terms
    assert "展示译名" not in target.search_terms
    roster = CharacterHeatEngine().load_season("2025-04")
    assert set(roster.people) == {11, 13}
    assert "甲号" in roster.terms[2, 11] and "歧义词" not in roster.terms[2, 11]

    def unexpected_asset(*args, **kwargs):
        pytest.fail("Hidden character portrait should never reach the cover store")

    monkeypatch.setattr("backend.web.routers.cover.get_asset", unexpected_asset)
    with TestClient(create_app(enable_background=False)) as web:
        first = web.get("/api/anime/101").json()
        second = web.get("/api/anime/102").json()
        assert first["anime"]["animeId"] == 1 and second["anime"]["animeId"] == 2
        assert "searchAliases" not in first["anime"] and "producers" not in first["anime"]
        assert first["sourceWork"]["adaptedVolume"] == 2
        assert second["sourceWork"]["adaptedVolume"] == 5
        assert first["sourceWork"]["volumes"] == second["sourceWork"]["volumes"] == 12
        assert [(p["charId"], p["role"], p["aliases"]) for p in first["characters"]] == [
            (11, "主角", ["甲号"])]
        assert [(p["charId"], p["role"]) for p in second["characters"]] == [
            (11, "配角"), (13, "客串")]
        for q in ("展示译名", "歧义词", "样例乙"):
            result = web.get("/api/search", params={"q": q}).json()
            assert not any(result.values())
        assert web.get("/api/heat/trend?charId=12").json()["work"] is None
        assert web.get("/api/heat/trend?charId=13").json()["work"]["animeId"] == 2
        assert web.get("/api/cover/character/12").status_code == 404
        assert web.get("/api/anime/1").status_code == 404
        assert web.get("/api/anime/3").json()["anime"]["bgmId"] is None
        _seed(split_catalog.catalog, """
            INSERT INTO ip(ip_id) VALUES ('bgm:150955');
            INSERT INTO anime(anime_id,bgm_id,ip_id) VALUES (4,3,'bgm:150955');
        """)
        assert web.get("/api/anime/3").status_code == 404


def test_published_versions_and_history_do_not_follow_roster_changes(split_catalog):
    paths = split_catalog
    store = HeatStore()
    result = BoardResult("2025-04", "seasonal", "2025-07-01T00:00:00+08:00", 90, "test", [
        ScoredEntry(2, 102, "fixture:1", "样例二", 100, 1, 1., 1, 1),
        ScoredEntry(3, None, None, "无外部编号", 30, 2, 0., 1, 1),
    ], {}, {})
    store.publish_board(result, males=[ScoredEntry(2, 213, "fixture:1", "样例丙", 90, 1, 1., 1, 1, char_id=13)],
                        females=[ScoredEntry(3, 211, None, "样例甲", 50, 1, 1., 1, 1, char_id=11)])
    _seed(paths.echo, """
        INSERT INTO curve_snapshot(as_of,model_version,anime_id,p_total,p_remain,announced,status)
        VALUES ('2025-07-01','test',1,.1,.1,0,'pending'),
               ('2025-07-01','test',2,.8,.7,0,'pending');
    """)
    _seed(paths.heat, """
        DELETE FROM eligible_character WHERE char_id=13;
        INSERT INTO ranking_entry(run_id,entity_type,entity_id,anime_id,char_id,title,rank,score,season_pct)
        SELECT run_id,'char_m','12',1,12,'样例乙',2,10,0 FROM ranking_run;
    """)
    assert set(CharacterHeatEngine().load_season("2025-04").people) == {11}
    _seed(paths.heat, "DELETE FROM eligible_anime WHERE anime_id=2")
    assert store.load_season_targets("2025-04") == []
    with TestClient(create_app(enable_background=False)) as web:
        stage = web.get("/api/aura/stage").json()
        assert stage["counts"] == {"anime": 2, "female": 1, "male": 1}
        assert stage["top15"]["male"][0]["charId"] == 13
        assert stage["top15"]["anime"][0]["curve"]["pRemain"] == .7
        assert not web.get("/api/heat/trend?charId=12").json()["rows"]
        second = web.get("/api/anime/102").json()
        assert second["heatHistory"][0]["animeId"] == second["curve"]["animeId"] == 2
        assert not web.get("/api/anime/101").json()["heatHistory"]
        third = web.get("/api/anime/3").json()
        assert third["ip"] is third["curve"] is None
        assert third["heatHistory"][0]["animeId"] == 3
        assert third["characterRanks"][0]["charId"] == 11
        assert repo.get_anime_history(102) == repo.get_anime_history(anime_id=2)
        with read_only() as con:
            assert con.execute("SELECT count(*) FROM heat.ranking_entry").fetchone()[0] == 5
