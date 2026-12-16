"""Integration tests against the installed AniHeat V2 database."""
from contextlib import closing
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import sqlite3

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.lib import db, timeutil
from backend.web import auth
from backend.web.app import create_app
from backend.web.shared import database, repo
from backend.web.windows import forecast


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    # 在副本里设置可预测的快照，不依赖后台建模进度，也不修改宿主数据库。
    target = tmp_path_factory.mktemp("web") / "anime.db"
    with database(repo.db_path) as source, closing(sqlite3.connect(target)) as dest:
        source.backup(dest)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(repo, "db_path", target)
        with TestClient(create_app(enable_background=False)) as connection:
            board = repo.get_board("2026-10")
            item = next(r for r in board["rows"] if r["bgm_id"] and r["ip_id"])
            repo.upsert_curve_snapshots("2099-01-01", "test", [
                dict(bgm_id=item["bgm_id"], ip_id=item["ip_id"], status="pending",
                     announced=0, p_total=0.8, p_remain=0.7, p_next_30=0.1,
                     p_next_90=0.3, window_prob=0.2, window_start="2099-02-01",
                     window_end="2099-03-02")
            ])
            yield connection


def get(client, path, **kwargs):
    response = client.get(path, **kwargs)
    assert response.status_code == 200, response.text[:300]
    return response.json()


def test_overview(client):
    data = get(client, "/api/overview")
    seasons = get(client, "/api/heat/seasons")
    assert len(seasons["seasons"]) >= 44
    assert data["season"] == seasons["seasons"][0]["season"]
    assert seasons["currentSeason"] in seasons["openSeasons"]
    assert data["stats"]["seasonCount"] == len(seasons["seasons"])
    assert data["stats"]["animeCount"] > 0 and data["stats"]["characterCount"] > 0
    assert data["heatTop"]["anime"] and len(data["heatTop"]["male"]) <= 6
    assert data["quote"]["text"] and data["modelVersion"]
    assert "highHigh" in data["quadrants"]
    assert data["goldenWindows"][0]["pNext30"] == 0.1
    assert data["sequelTop"][0]["pRemain"] == 0.7


@pytest.mark.parametrize("kind", ["anime", "male", "female"])
def test_board(client, kind):
    board = get(client, "/api/heat/board", params=dict(season="2026-10", type=kind))
    assert board["hasPoster"] and board["posterUrl"].startswith("/api/poster?")
    row = board["rows"][0]
    assert {"seasonPct", "historyPct", "pRemain", "pTotal", "announced", "banLabel"} <= row.keys()
    assert 0 <= row["historyPct"] <= 1


def test_profile_and_search(client):
    rows = get(client, "/api/heat/board?season=2026-10")["rows"]
    row = next(r for r in rows if r["bgmId"] and r["ipId"])
    bid = row["bgmId"]
    data = get(client, f"/api/anime/{bid}?include=series")
    assert data["anime"]["bgmId"] == bid
    assert data["heatHistory"] and data["ipHistory"]
    assert {"characters", "peers", "curve", "series", "characterRanks"} <= data.keys()
    assert get(client, "/api/heat/trend", params={"ipId": row["ipId"]})["rows"]
    result = get(client, "/api/search", params={"q": str(bid)})
    assert result["anime"][0]["bgmId"] == bid
    assert {"ips", "characters"} <= result.keys()


def test_curve(client):
    windows = get(client, "/api/curve/windows?limit=5")["items"]
    assert len(windows) == 1
    assert {"nameCn", "studio", "endDate"} <= windows[0].keys()
    assert all(not w["announced"] and 0 <= w["windowProb"] <= 1 for w in windows)
    data = get(client, "/api/curve/list?status=pending&sort=pNext90&year=&limit=3")
    assert len(data["items"]) == data["total"] == 1
    assert data["model"] == get(client, "/api/curve/model")
    assert all(row["status"] == "pending" for row in data["items"])


def test_conditional_window_includes_last_day():
    survival = np.full(366, 0.5)
    survival[30:] = 0.45
    survival[90:] = 0.4
    survival[336:] = 0.3
    survival[365] = 0.1
    today = date(2026, 1, 1)
    row = forecast(today, survival, 2 / 3)
    assert row["p_next_30"] == pytest.approx(0.05 * 0.8 / 0.6)
    assert row["p_next_90"] == pytest.approx(0.1 * 0.8 / 0.6)
    assert row["window_prob"] == pytest.approx(0.3 * 0.8 / 0.6)
    assert (date.fromisoformat(row["window_start"]) - today).days == 336
    assert (date.fromisoformat(row["window_end"]) - today).days == 365


def test_media(client):
    quotes = get(client, "/api/quotes")
    assert quotes and {"text", "char", "work", "lines"} <= quotes[0].keys()
    tracks = get(client, "/api/music")["tracks"]
    if tracks:
        url = tracks[0]["url"]
        part = client.get(url, headers={"Range": "bytes=0-0"})
        assert part.status_code == 206 and len(part.content) == 1
        assert part.headers["content-range"].startswith("bytes 0-0/")
        assert client.get(url, headers={"Range": "bytes=-0"}).status_code == 416


def test_cold_poster(client, monkeypatch):
    from backend.server import boards
    from PIL import Image

    board = repo.get_boards("2026-10")
    draw = Mock(return_value=Image.new("RGB", (2, 2)))
    monkeypatch.setattr(boards.poster, "draw_dashboard", draw)
    boards._render.cache_clear()
    for season in ("2026-10", "2026年10月"):
        response = client.get("/api/poster", params={"season": season})
        assert response.status_code == 200 and response.content.startswith(bytes.fromhex("89504e47"))
        assert response.headers["content-type"] == "image/png"
    draw.assert_called_once()
    for group, rows in zip(("anime", "male", "female"), draw.call_args.args[:3]):
        first = board[group][0]
        assert rows[0][1]["score"] == int(first["score"])
        if group != "anime":
            assert rows[0][1]["anime"] == first["anime_raw"]
    monkeypatch.setattr(repo, "get_boards", lambda key: dict(board, run_id=board["run_id"] + 1))
    assert client.get("/api/poster?season=2026-10").status_code == 200
    assert draw.call_count == 2
    monkeypatch.setattr(repo, "get_boards", lambda key: None)
    assert client.get("/api/poster?season=2026-10").status_code == 404
    boards._render.cache_clear()


@pytest.mark.parametrize("url", ["/api/talk/posts", "/api/nope", "/api/talk/me"])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_json_not_found(client, url, method):
    response = client.request(method, url)
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_auth(client, monkeypatch, tmp_path):
    monkeypatch.setattr(auth, "ROOT", tmp_path)
    monkeypatch.delenv("ANIHEAT_ADMIN_TOKEN", raising=False)
    response = client.get("/api/admin/session")
    assert response.status_code == 503
    assert response.json() == {"code": "admin_disabled", "message": "管理控制台未配置口令"}
    (tmp_path / "data").mkdir()
    (tmp_path / "data/admins.json").write_text('{"admin_token":"local"}', encoding="utf-8")
    local = {"Authorization": "Bearer local"}
    assert get(client, "/api/admin/session", headers=local)["admin"]
    monkeypatch.setenv("ANIHEAT_ADMIN_TOKEN", "test-token")
    assert client.get("/api/admin/session", headers=local).status_code == 401
    for path in ("session", "health", "catalog?season=2026-10", "jobs"):
        url = "/api/admin/" + path
        assert client.get(url).status_code == 401
        assert client.get(url, headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert get(client, url, headers={"Authorization": "Bearer test-token"})
    assert client.get("/api/admin/session?token=test-token").status_code == 401
    assert client.post("/api/admin/index/rebuild").status_code == 401


def test_force_heat_requires_admin_and_shared_cooldown(client, monkeypatch, tmp_path):
    monkeypatch.setenv("ANIHEAT_ADMIN_TOKEN", "test-token")
    monkeypatch.setattr(db, "WEB_DB", str(tmp_path / "web.db"))
    monkeypatch.setattr(db, "_web_ready", False)
    with database(repo.db_path) as con:
        first, second = con.execute("""
            SELECT anime_id, bgm_id, ip_id FROM anime JOIN ip USING(ip_id)
            WHERE bgm_id > 0 GROUP BY ip_id LIMIT 2
        """).fetchall()
    now = 1_800_000_000
    monkeypatch.setattr(timeutil, "ts", lambda: now)
    lookup = AsyncMock(return_value={"heat": 123})
    monkeypatch.setattr(client.app.state, "heat_scheduler", SimpleNamespace(lookup_ip_heat=lookup))
    headers = {"Authorization": "Bearer test-token"}
    url = "/api/heat"
    params = dict(anime_id=first["anime_id"], force=1)
    assert client.get(url, params=params).status_code == 401
    assert client.get(url, params=params, headers={"Authorization": "Bearer wrong"}).status_code == 401
    lookup.assert_not_awaited()
    assert get(client, url, params=params, headers=headers)["heat"] == 123
    assert lookup.await_args.kwargs["force"] is True
    now += 599
    for key in ("bgm_id", "ip_id"):
        assert client.get(url, params={key: first[key], "force": 1}, headers=headers).status_code == 429
    assert lookup.await_count == 1
    assert get(client, url, params=dict(ip_id=second["ip_id"], force=1), headers=headers)["heat"] == 123
    assert get(client, url, params=dict(anime_id=first["anime_id"]))["heat"] == 123
    now += 1
    assert get(client, url, params=params, headers=headers)["heat"] == 123


def test_admin_default_deep_count(client, monkeypatch):
    monkeypatch.setenv("ANIHEAT_ADMIN_TOKEN", "test-token")
    submit = Mock(return_value={"status": "queued"})
    monkeypatch.setattr(client.app.state, "heat_scheduler", SimpleNamespace(submit_board=submit), raising=False)
    response = client.post("/api/admin/jobs", json={"season": "2026-10"},
                           headers={"Authorization": "Bearer test-token"})
    assert response.status_code == 202
    submit.assert_called_once_with("2026-10", period_type="seasonal", deep_count=20)
