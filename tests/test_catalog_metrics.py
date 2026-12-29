"""Real AniHeat entry points against the independent AniDB V3 split fixture."""
from contextlib import closing
from datetime import datetime
import sqlite3
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.heat.schema import read_only
from backend.heat.store import HeatStore
from backend.heat_index.repository import HeatIndexRepository
from backend.lib import timeutil
from backend.web.app import create_app
from scripts.maintenance.season_check import _check_season


def _freeze(monkeypatch, instant):
    now = datetime.fromisoformat(instant).astimezone(timeutil.TZ)
    monkeypatch.setattr(timeutil, "now", lambda: now)


def test_v3_detail_preserves_zeros_missing_values_and_edition_boundaries(split_catalog, monkeypatch):
    paths = split_catalog
    with closing(sqlite3.connect(paths.catalog)) as con, con:
        con.executescript("""
            INSERT INTO anime_metric_snapshot
                (anime_id,captured_at,source,bgm_score,bgm_votes,mal_members,quality) VALUES
              (1,'2025-04-01T18:00:00.000001Z','bgm',9,33,50,'ok'),
              (1,'2025-04-01T18:00:00.0000001Z','bad',9,44,50,'ok'),
              (1,'2025-04-02T01:59:59','naive',9,55,50,'ok'),
              (1,'2025-04-01T18:00:00Z','invalid',11,-1,-1,'ok');
        """)
    repo = HeatIndexRepository(paths.catalog)
    _freeze(monkeypatch, "2025-04-01T17:59:59.999999Z")
    assert repo.get_anime_detail(101)["bgm_votes"] == 12
    _freeze(monkeypatch, "2025-04-02T03:00:00+09:00")
    with TestClient(create_app(enable_background=False)) as client:
        profile = client.get("/api/anime/101").json()
        anime = profile["anime"]
        assert (anime["bgmScore"], anime["bgmVotes"], anime["malMembers"]) == (7.5, 0, None)
        assert (profile["ip"]["biliHeat"], profile["ip"]["pixivIllusts"]) == (0, 8)
        assert anime["heatUpdatedAt"] == "2025-04-02T01:00:00+08:00"
        other = client.get("/api/anime/102").json()["anime"]
        assert other["bgmVotes"] is None and other["biliHeat"] == 0
    unbound = repo.get_anime_detail(3)
    assert all(unbound[k] is None for k in ("bgm_id", "ip_id", "bgm_votes", "bili_heat", "heat_updated_at"))
    _freeze(monkeypatch, "2025-04-01T18:00:00.000001Z")
    assert repo.get_anime_detail(101)["bgm_votes"] == 33


def test_v3_product_heat_age_quality_and_release_cutoffs(split_catalog, monkeypatch):
    paths = split_catalog
    with closing(sqlite3.connect(paths.catalog)) as con, con:
        con.execute("""INSERT INTO ip_metric_snapshot(ip_id,captured_at,source,bili_heat,pixiv_illusts,quality)
                       VALUES ('fixture:1','2025-04-05T12:00:00Z','pixiv',999,0,'ok')""")
    with closing(sqlite3.connect(paths.heat)) as con, con:
        con.executescript("""
            INSERT INTO ip_heat(ip_id,captured_at,source,bili_heat,quality) VALUES
              ('fixture:1','2025-04-04T16:00:00.123456Z','bili_v2',0,'confirmed_empty'),
              ('fixture:1','2025-04-05T00:00:00.123455+08:00','bili_v2',7,'measured'),
              ('fixture:1','2025-04-05T14:00:00Z','bili_v2',-1,'measured'),
              ('fixture:1','2025-04-05T15:59:59','bili_v2',20,'measured'),
              ('fixture:1','2025-04-05T16:00:00.1234567Z','bili_v2',21,'measured'),
              ('fixture:1','2025-04-06T16:00:00Z','bili_v2',22,'measured');
        """)
    _freeze(monkeypatch, "2025-04-06T00:00:00.123456+08:00")
    store = HeatStore(paths.catalog)
    repo = HeatIndexRepository(paths.catalog)
    detail = repo.get_anime_detail(101)
    assert detail["bili_heat"] == detail["pixiv_illusts"] == 0
    assert detail["heat_updated_at"] == "2025-04-04T16:00:00.123456Z"
    assert store.get_latest_ip_heat("fixture:1", max_age_hours=24)["bili_heat"] == 0
    assert store.pending_ips(1) == []
    assert store.pending_ips(0) == ["fixture:1"]
    with TestClient(create_app(enable_background=False)) as client:
        result = client.get("/api/heat?bgm_id=101").json()
        assert result["cached"] and result["heat"] == 0 and result["quality"] == "confirmed_empty"
        _freeze(monkeypatch, "2025-04-06T00:00:00.123457+08:00")
        assert client.get("/api/heat?anime_id=1").status_code == 503
    assert store.get_latest_ip_heat("fixture:1", max_age_hours=24) is None
    assert store.pending_ips(1) == ["fixture:1"]
    with closing(sqlite3.connect(paths.heat)) as con, con:
        con.execute("""INSERT INTO ip_heat(ip_id,captured_at,source,bili_heat,quality)
                       VALUES ('fixture:1','2025-04-05T16:00:00Z','legacy',13,'legacy')""")
    assert repo.get_anime_detail(102)["bili_heat"] == 13
    assert store.get_latest_ip_heat("fixture:1", max_age_hours=24) is None
    assert store.pending_ips(1) == ["fixture:1"]


def test_season_check_distinguishes_zero_votes_from_unknown(split_catalog, monkeypatch):
    _freeze(monkeypatch, "2025-04-01T18:00:00Z")
    chars = [SimpleNamespace(anime_id=aid, ip_id=str(aid), title="测试角色", score=4_000_000)
             for aid in (1, 2)]
    with read_only(split_catalog.catalog) as con:
        lines = _check_season(con, ([], chars, lambda _: {}), "2025-04")
    cold, = [line for line in lines if "冷番" in line]
    assert "样例一" in cold and "0 人评分" in cold


def test_season_check_compares_character_to_another_edition_representing_the_series(split_catalog):
    series = SimpleNamespace(anime_id=1, ip_id="series", title="正篇", flags=(), score=1_000_000, bgm_id=None)
    side = SimpleNamespace(anime_id=2, ip_id="series", title="外传角色", score=2_000_000)
    with read_only(split_catalog.catalog) as con:
        lines = _check_season(con, ([series], [side], lambda _: {}), "2025-04")
    assert any("外传角色《正篇》" in line and "> 番剧" in line for line in lines)


def test_split_v2_keeps_date_only_values_and_product_heat(tmp_path, monkeypatch):
    from anidb import access
    from anidb.db_v2.v2_schema import init_v2_db, open_v2
    from anidb.migrate import split
    from backend.db_v2 import v2_schema

    source = tmp_path / "single.db"
    init_v2_db(source)
    with open_v2(source) as con:
        con.executescript("""
            INSERT INTO ip(ip_id,name_cn) VALUES ('v2:1','旧系列');
            INSERT INTO anime(anime_id,ip_id,bgm_id,name_cn) VALUES (1,'v2:1',101,'旧作品');
            INSERT INTO anime_metric_snapshot(anime_id,captured_at,source,bgm_votes,quality)
                VALUES (1,'2025-04-01','bgm',0,'legacy');
            INSERT INTO ip_metric_snapshot(ip_id,captured_at,source,bili_heat,pixiv_illusts,quality)
                VALUES ('v2:1','2025-04-02','legacy',7,0,'legacy');
        """)
    catalog, heat, echo = (tmp_path / name for name in ("anime.db", "heat.db", "echo.db"))
    split(source, catalog, heat, echo)
    monkeypatch.setattr(access, "CATALOG", catalog)
    monkeypatch.setattr(v2_schema, "CATALOG", catalog)
    monkeypatch.setattr(access, "HEAT", heat)
    monkeypatch.setattr(access, "ECHO", echo)
    for path in (source, catalog):
        row = HeatIndexRepository(path).get_anime_detail(101)
        assert (row["bgm_votes"], row["bgm_score"], row["pixiv_illusts"]) == (0, None, 0)
        assert (row["bili_heat"], row["heat_updated_at"]) == (7, "2025-04-02")
        assert HeatStore(path).get_latest_ip_heat("v2:1") is None
