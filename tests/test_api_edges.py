"""Public API regressions against small, isolated V2 databases."""
from contextlib import contextmanager

import pytest
from tests.snapshots import seed_curves
from fastapi.testclient import TestClient

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.web.app import create_app
from backend.web.routers import curve
from backend.web.shared import database, repo


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = tmp_path / "anime.db"
    init_v2_db(path)
    monkeypatch.setattr(repo, "db_path", path)
    with TestClient(create_app(enable_background=False)) as connection:
        yield connection


def test_trend_echoes_only_the_normalized_target(client):
    path = "/api/heat/trend"
    ip = client.get(path, params={"ipId": " bgm:42 "}).json()
    assert ip == dict(ipId="bgm:42", charId=None, rows=[], work=None)
    char = client.get(path, params={"ipId": " ", "charId": 42}).json()
    assert char == dict(ipId=None, charId=42, rows=[], work=None)
    assert client.get(path, params={"ipId": " ", "charId": 0}).status_code == 422
    assert client.get(path, params={"ipId": " bgm:42 ", "charId": 42}).status_code == 400


def test_exact_search_before_truncation(client):
    with open_v2(repo.db_path) as con:
        con.executemany("INSERT INTO character(char_id, name_cn) VALUES (?,?)",
                        [(i, f"小爱{i}") for i in range(1, 14)] +
                        [(14, "其他角色"), (15, "有别名的角色"), (16, "爱")])
        con.execute("INSERT INTO character(char_id, name_cn, status) VALUES (17,'爱','hidden')")
        con.executemany("""
            INSERT INTO alias(entity_type,entity_id,term,term_norm,verdict)
            VALUES ('char',?,'爱','爱',?)
        """, [("14", "allow"), ("14", "deny"), ("15", "allow")])
        con.executemany("INSERT INTO ip(ip_id, name_cn) VALUES (?,?)",
                        [("a", "爱之旅"), ("b", "爱")])
        con.executemany("INSERT INTO anime(bgm_id, name_en) VALUES (?,?)",
                        [(21, "Echo Echo"), (22, "Echo"), (23, "21")])
    data = client.get("/api/search", params={"q": " 爱 "}).json()
    chars = [r["charId"] for r in data["characters"]]
    assert chars == [16, 15, *range(1, 11)]
    assert [r["ipId"] for r in data["ips"]] == ["b", "a"]
    full = client.get("/api/search", params={"q": "爱", "limit": 100}).json()
    assert [r["charId"] for r in full["characters"]] == [16, 15, *range(1, 14)]
    assert client.get("/api/search?q=echo&limit=1").json()["anime"][0]["bgmId"] == 22
    assert client.get("/api/search?q=21&limit=1").json()["anime"][0]["bgmId"] == 21


def seed_default_curves():
    with open_v2(repo.db_path) as con:
        con.executemany("INSERT INTO anime(bgm_id,name_cn,name_en,season) VALUES (?,?,?,?)",
                        [(1, "逆转裁判", "Ace Attorney", "2016-04"),
                         (2, "逆转裁判 第二季", "Ace Attorney Season 2", "2018-10"),
                         (3, None, None, "2018-10")])
    seed_curves(repo, "2026-12-15", "test", [
        dict(bgm_id=1, status="completed", p_total=.9, announced=0),
        dict(bgm_id=2, status="pending", p_total=.3, announced=0),
        dict(bgm_id=3, status="pending", p_total=.3, announced=0),
    ])


def test_curve_search_english_and_whitespace(client):
    seed_default_curves()
    params = dict(status="all", q=" ace ATTORNEY ")
    path = "/api/curve/list"
    assert client.get(path, params=params).json()["total"] == 2
    one = client.get(path, params={**params, "season": "2018-10"}).json()
    assert [r["bgmId"] for r in one["items"]] == [2]
    assert client.get(path, params={"status": "all", "q": "  "}).json()["total"] == 3


def test_curve_pagination_ranks_public_probabilities(client):
    seed_default_curves()
    params = dict(status="all", sort="pTotal", limit=1)
    pages = [client.get("/api/curve/list", params={**params, "offset": i}).json()
             for i in range(4)]
    assert all(page["total"] == 3 for page in pages)
    assert pages[-1]["items"] == []
    assert [(r["bgmId"], r["pTotal"]) for page in pages for r in page["items"]] == [
        (2, .3), (3, .3), (1, None)]


def test_curve_total_and_page_share_snapshot(client, monkeypatch):
    seed_default_curves()

    @contextmanager
    def publish_between_queries(path):
        with database(path) as con:
            def trace(sql):
                if "SELECT c.*" in sql:
                    seed_curves(repo, "2026-12-15", "test", [
                        dict(bgm_id=3, status="pending", p_total=.5, announced=0)
                    ], replace_batch=True)
            con.set_trace_callback(trace)
            yield con

    monkeypatch.setattr(curve, "database", publish_between_queries)
    data = client.get("/api/curve/list?status=all").json()
    assert len(data["items"]) == data["total"] == 3
    with database(repo.db_path) as con:
        assert con.execute("SELECT count(*) FROM curve_snapshot").fetchone()[0] == 1
