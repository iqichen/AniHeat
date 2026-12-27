"""Published boards must survive missing, stale, or malformed optional predictions."""
import json
from unittest.mock import Mock
import zlib

import pytest
from fastapi.testclient import TestClient

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.web import echo
from backend.web.app import create_app
from backend.web.shared import repo
from tests.snapshots import seed_curves


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = tmp_path / "anime.db"
    init_v2_db(path)
    monkeypatch.setattr(repo, "db_path", path)
    with open_v2(path) as con:
        con.executescript("""
            INSERT INTO anime(anime_id,bgm_id,mal_id,name_cn,season,start_date,end_date)
            VALUES (1,101,11,'作品甲','2018-10','2018-10-01','2018-12-31'),
                   (2,102,12,'作品乙','2018-10','2018-10-02','2018-12-30');
            INSERT INTO ranking_run(run_id,season,period_type,period_key,as_of,half_days,
                                    algorithm_version,created_at)
            VALUES (1,'2018-10','seasonal','2018-10','2018-12-31',7,'fixture','2026-12-01'),
                   (2,'2019-01','seasonal','2019-01','2019-03-31',7,'fixture','2026-12-01');
            INSERT INTO ranking_entry(run_id,entity_id,anime_id,title,rank,score,season_pct,video_count,up_count)
            VALUES (1,'1',1,'作品甲',1,100,1,10,5),(1,'2',2,'作品乙',2,0,0,0,0);
        """)
    with TestClient(create_app(enable_background=False)) as connection:
        yield connection


def test_stage_without_echo_uses_only_the_board_snapshot(client, monkeypatch):
    lookup = Mock(wraps=repo.get_latest_curve_meta)
    monkeypatch.setattr(repo, "get_latest_curve_meta", lookup)
    stage = client.get("/api/aura/stage?period=weekly").json()
    lookup.assert_not_called()
    assert (stage["season"], stage["period"], stage["hasWeekly"]) == ("2018-10", "seasonal", False)
    assert stage["asOf"] is stage["modelVersion"] is None
    rows = stage["top15"]["anime"]
    assert [row["forecastState"] for row in rows] == ["unavailable", "unavailable"]
    assert all(row["curve"] is None and row["topVideos"] == [] for row in rows)
    assert [(r["videoCount"], r["upCount"]) for r in rows] == [(10, 5), (0, 0)]
    assert client.get("/api/heat/board?season=2019-01").json()["rows"] == []
    assert client.get("/api/heat/board?season=2018-10&type=female").json()["rows"] == []
    assert client.get("/api/aura/stage?season=2019-01").status_code == 404
    response = client.get("/api/curve/detail?bgm_id=101")
    assert response.status_code == 503 and response.json()["code"] == "curve_unavailable"


def test_old_snapshot_without_details_preserves_original_day_and_rank(client):
    seed_curves(repo, "2020-01-01", "legacy", [
        dict(bgm_id=101, status="pending", p_total=.5, p_remain=.2, announced=0)
    ])
    stage = client.get("/api/aura/stage").json()
    assert (stage["asOf"], stage["modelVersion"]) == ("2020-01-01", "legacy")
    first, second = stage["top15"]["anime"]
    assert first["curve"]["generationId"] is None and first["curve"]["pRemain"] == .2
    assert second["rank"] == 2 and second["curve"] is None
    profile = client.get("/api/anime/101?include=series").json()
    assert profile["curve"]["asOf"] == "2020-01-01" and profile["series"] is None
    assert client.get("/api/curve/detail?bgm_id=101").status_code == 404


def test_same_name_characters_keep_their_own_work_and_evidence(client):
    with open_v2(repo.db_path) as con:
        con.executescript("""
            INSERT INTO character(char_id,name_cn,gender) VALUES (1,'同名','M'),(2,'同名','M');
            INSERT INTO ranking_entry(run_id,entity_type,entity_id,anime_id,char_id,title,rank,
                                      score,season_pct,video_count,up_count)
            VALUES (1,'char_m','1',1,1,'同名',1,8,1,1,1),(1,'char_m','2',2,2,'同名',2,7,0,1,1);
            INSERT INTO ranking_top_video(run_id,entity_type,entity_id,position,bvid,title,contribution,contrib_pct)
            VALUES (1,'anime',1,1,'BVother','作品',10,.1),
                   (1,'char_m',1,1,'BVone','角色甲',8,1),(1,'char_m',2,1,'BVtwo','角色乙',7,1);
        """)
    stage = client.get("/api/aura/stage").json()["top15"]["male"]
    board = client.get("/api/heat/board?season=2018-10&type=male").json()["rows"]
    for group in (stage, board):
        assert [(r["charId"], r["charRaw"], r["animeRaw"], r["topVideos"][0]["bvid"]) for r in group] == [
            (1, "同名", "作品甲", "BVone"), (2, "同名", "作品乙", "BVtwo")]
    for row in board:
        trend = client.get("/api/heat/trend", params={"charId": row["charId"]}).json()["rows"]
        assert [r["topVideos"] for r in trend] == [row["topVideos"]]


def _publish_detail(*, payload=None, change=None, generation="current"):
    seed_curves(repo, "2026-12-20", "v1", [
        dict(bgm_id=101, status="pending", p_total=.5, p_remain=.2, announced=0,
             generation_id=generation, prediction_source="model")
    ], replace_batch=True)
    if payload is None:
        detail = dict(bgm_id=101, as_of="2026-12-20", model_version="v1", status="ok",
                      series={"day": [1], "p": [.2]})
        if generation:
            detail["generation_id"] = generation
        detail.update(change or {})
        payload = zlib.compress(json.dumps(detail).encode())
    with open_v2(repo.db_path) as con:
        con.execute("CREATE TABLE curve_detail(bgm_id INTEGER PRIMARY KEY, payload BLOB NOT NULL)")
        con.execute("INSERT INTO curve_detail VALUES (101, ?)", (payload,))


@pytest.mark.parametrize(("generation", "change"), [
    ("current", {}), (None, {}), (None, {"as_of": "2026-12-20T00:00:00+08:00"}),
    (None, {"as_of": None, "today": "2026-12-20"}),
])
def test_aligned_details_work_with_or_without_legacy_generation(client, generation, change):
    _publish_detail(generation=generation, change=change)
    detail = client.get("/api/curve/detail?bgm_id=101")
    assert detail.status_code == 200 and detail.json()["series"]["day"] == [1]
    assert client.get("/api/anime/101?include=series").json()["series"]["p"] == [.2]


@pytest.mark.parametrize("params", [
    {"payload": b"invalid compressed data"},
    {"payload": zlib.compress(b"not JSON")},
    {"payload": zlib.compress(b"[]")},
    {"change": {"series": "not a series"}},
    {"change": {"series": {"day": [1], "p": []}}},
    {"change": {"series": {"day": [1], "p": [float("nan")]}}},
    {"change": {"generation_id": "replaced"}},
    {"change": {"bgm_id": 102}},
    {"change": {"as_of": "2026-12-19"}},
    {"change": {"model_version": "v2"}},
])
def test_corrupt_or_mismatched_curve_keeps_profile_and_board_available(client, params):
    _publish_detail(**params)
    response = client.get("/api/curve/detail?bgm_id=101")
    assert response.status_code == 404 and response.json()["code"] == "curve_not_found"
    profile = client.get("/api/anime/101?include=series").json()
    assert profile["series"] is None and profile["curve"]["generationId"] == "current"
    assert client.get("/api/aura/stage").json()["top15"]["anime"][0]["rank"] == 1


def test_bad_model_metadata_cannot_break_public_lists(client):
    with open_v2(repo.db_path) as con:
        con.execute("INSERT INTO echo_meta VALUES ('model','{')")
    for path in ("/api/meta", "/api/curve/list", "/api/curve/windows"):
        assert client.get(path).json()["model"] == {"name": "Kizashi"}


def test_orphaned_and_legacy_details_never_supply_a_missing_snapshot(client):
    _publish_detail(generation=None, change={"as_of": "2026-12-19"})
    assert client.get("/api/curve/detail?bgm_id=101").status_code == 404
    seed_curves(repo, "2026-12-21", "v1", [
        dict(bgm_id=102, status="pending", p_total=.6, p_remain=.3, announced=0)
    ])
    assert client.get("/api/curve/detail?bgm_id=101").status_code == 404
    profile = client.get("/api/anime/101?include=series").json()
    assert profile["curve"] is None and profile["series"] is None


def _replace_generation():
    with open_v2(repo.db_path) as con:
        detail = json.loads(zlib.decompress(con.execute("SELECT payload FROM curve_detail").fetchone()[0]))
        detail.update(generation_id="replacement", series={"day": [2], "p": [.4]})
        con.execute("UPDATE curve_detail SET payload=?", (zlib.compress(json.dumps(detail).encode()),))
        con.execute("UPDATE curve_snapshot SET generation_id='replacement', p_remain=.4")
        con.execute("INSERT INTO echo_meta VALUES ('generation','replacement')")


def test_detail_uses_one_snapshot_during_republication(client, monkeypatch):
    _publish_detail()
    lookup = echo.latest_curve_meta

    def switch_after_read(con):
        batch = lookup(con)
        _replace_generation()
        return batch

    with monkeypatch.context() as patch:
        patch.setattr(echo, "latest_curve_meta", switch_after_read)
        current = client.get("/api/curve/detail?bgm_id=101").json()
    assert current["generationId"] == "current" and current["series"]["day"] == [1]
    newer = client.get("/api/curve/detail?bgm_id=101").json()
    assert newer["generationId"] == "replacement" and newer["series"]["day"] == [2]


def test_profile_omits_a_curve_replaced_after_its_summary(client, monkeypatch):
    _publish_detail()
    read = echo.service.detail_payload

    def switch_before_read(bid):
        _replace_generation()
        return read(bid)

    monkeypatch.setattr(echo.service, "detail_payload", switch_before_read)
    profile = client.get("/api/anime/101?include=series").json()
    assert profile["curve"]["generationId"] == "current" and profile["series"] is None
