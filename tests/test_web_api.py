"""Integration tests against the installed AniHeat V2 database."""
from contextlib import closing
from datetime import date
from unittest.mock import Mock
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
            others = [r for r in board["rows"] if r["bgm_id"] and r["bgm_id"] != item["bgm_id"]]
            other, completed = others[:2]
            repo.upsert_curve_snapshots("2099-01-01", "test", [
                dict(bgm_id=item["bgm_id"], ip_id=item["ip_id"], status="pending",
                     announced=0, p_total=0.8, p_remain=0.7, p_next_30=0.1,
                     p_next_90=0.3, window_prob=0.2, window_start="2099-02-01",
                     window_end="2099-03-02"),
                dict(bgm_id=other["bgm_id"], ip_id=other["ip_id"], status="pending",
                     announced=0, p_total=0.6, p_remain=0.5, p_next_30=0.15,
                     window_prob=0.18, window_start="2099-02-02", window_end="2099-03-03"),
                dict(bgm_id=completed["bgm_id"], status="completed", announced=0,
                     p_total=0.9, window_prob=0.9, window_start="2099-02-02", window_end="2099-03-03")
            ])
            yield connection


def get(client, path, **kwargs):
    response = client.get(path, **kwargs)
    assert response.status_code == 200, response.text[:300]
    return response.json()


def test_metadata(client):
    data = get(client, "/api/meta")
    seasons = get(client, "/api/heat/seasons")
    assert len(seasons["seasons"]) >= 44
    assert seasons["currentSeason"] in seasons["openSeasons"]
    assert data["stats"]["seasonCount"] == len(seasons["seasons"])
    assert data["stats"]["animeCount"] > 0 and data["stats"]["characterCount"] > 0
    assert data["modelVersion"] == "test" and data["asOf"] == "2099-01-01"
    assert client.post("/api/event", json={"kind": "unknown"}).status_code == 400


@pytest.mark.parametrize("kind", ["anime", "male", "female"])
def test_board(client, kind):
    board = get(client, "/api/heat/board", params=dict(season="2026-10", type=kind))
    row = board["rows"][0]
    assert {"seasonPct", "historyPct", "pRemain", "pTotal", "announced", "banLabel"} <= row.keys()
    assert 0 <= row["historyPct"] <= 1


def test_heat_hall(client):
    data = get(client, "/api/heat/hall")
    champions, hall = data["champions"], data["hall"]
    seasons = get(client, "/api/heat/seasons")["seasons"]
    assert [(c["season"], c["animeCount"]) for c in champions] == [
        (s["season"], s["animeCount"]) for s in seasons if s["animeCount"]
    ]
    first = champions[0]
    board = get(client, "/api/heat/board", params={"season": first["season"]})
    assert first["animeId"] == board["rows"][0]["animeId"]
    assert len(hall) == len({item["animeId"] for item in hall}) == 50
    with database(repo.db_path) as con:
        scores = con.execute("""
            SELECT max(e.score) FROM ranking_run r JOIN ranking_entry e USING(run_id)
            WHERE r.period_type='seasonal' AND r.is_current=1 AND r.status<>'draft'
              AND e.entity_type='anime' AND e.anime_id IS NOT NULL
            GROUP BY e.anime_id ORDER BY max(e.score) DESC LIMIT 50
        """)
        assert [item["score"] for item in hall] == [row[0] for row in scores]
    for item in champions + hall:
        assert {"nameCn", "titleRaw", "bgmId", "season", "score", "coverUrl"} <= item.keys()
        assert not item["coverUrl"] or item["coverUrl"].startswith("/api/cover/")


def test_stage(client):
    default = get(client, "/api/aura/stage")
    assert default["season"] == default["seasons"][0]
    assert get(client, "/api/aura/stage?season=2016-01")["season"] == "2016-01"
    assert default["seasons"] == sorted(default["seasons"], reverse=True)
    assert default["sourceNote"] == "基于 B 站投稿视频统计"
    assert default["asOf"] == "2099-01-01" and default["modelVersion"] == "test"
    data = get(client, "/api/aura/stage?season=2026-10")
    assert data["season"] == "2026-10"
    common = {"bgmId", "ipId", "coverUrl", "rank", "rankDelta", "score", "scoreChangePct",
              "seasonPct", "historyPct", "videoCount", "upCount", "topVideos", "flags"}
    for kind in ("anime", "male", "female"):
        board = get(client, "/api/heat/board", params={"season": data["season"], "type": kind})
        for key in ("boardId", "capturedAt", "indexedAt"):
            assert data[key] == board[key]
        rows = data["top15"][kind]
        assert data["counts"][kind] == len(board["rows"])
        assert len(rows) == min(15, data["counts"][kind])
        fields = ({"animeId", "titleRaw", "nameCn", "banLabel", "curve",
                   "forecastState", "predictionSource", "airingStatus"}
                  if kind == "anime" else {"charId", "charRaw", "animeRaw"})
        for row, full in zip(rows, board["rows"]):
            assert common | fields <= row.keys()
            for field in common - {"topVideos"}:
                assert row[field] == full[field]
            assert row["topVideos"] == full["topVideos"][:3]
            assert row["ipId"] is None or isinstance(row["ipId"], str)
    curve = next(r["curve"] for r in data["top15"]["anime"] if r["curve"] and r["curve"]["pRemain"] == 0.7)
    assert curve["announced"] is False and curve["pNext30"] == 0.1
    assert {"status", "pTotal", "pNext90", "windowProb", "windowStart", "windowEnd", "announceDate"} <= curve.keys()
    assert client.get("/api/aura/stage?season=bad").status_code == 400
    assert client.get("/api/aura/stage?season=1900-01").status_code == 404


@pytest.mark.parametrize("limit", [0, 16])
def test_stage_invalid_limit(limit):
    with pytest.raises(ValueError):
        repo.get_stage(limit=limit)


def test_stage_bounded_query(client, monkeypatch):
    expected = repo.get_boards("2026-10")
    monkeypatch.setattr(repo, "get_boards", Mock(side_effect=AssertionError("unexpected full board")))
    monkeypatch.setattr(repo, "list_seasons", Mock(side_effect=AssertionError("unexpected season counts")))
    stage = repo.get_stage("2026-10", limit=3)
    assert stage["board_id"] == expected["board_id"]
    for kind in ("anime", "male", "female"):
        assert stage["counts"][kind] == len(expected[kind])
        assert len(stage[kind]) == min(len(expected[kind]), 3)
        for entry, full in zip(stage[kind], expected[kind]):
            assert entry["entity_id"] == full["entity_id"]
            assert entry["historyPct"] == full["historyPct"]
            assert entry["top_videos"] == full["top_videos"][:3]
    assert get(client, "/api/aura/stage?season=2026-10")["counts"] == stage["counts"]


def test_weekly_stage_and_boards(client, tmp_path, monkeypatch):
    from backend.db_v2.v2_schema import init_v2_db, open_v2

    path = tmp_path / "weekly.db"
    init_v2_db(path)
    monkeypatch.setattr(repo, "db_path", path)

    def publish(rid, season, period, day):
        with open_v2(path) as con:
            con.execute("""
                INSERT INTO ranking_run(run_id,season,period_type,period_key,as_of,half_days,algorithm_version,created_at)
                VALUES (?,?,?,?,?,7,'test',?)
            """, (rid, season, period, day, day, day))
            con.executemany("""
                INSERT INTO ranking_entry(run_id,entity_type,entity_id,title,rank,score,season_pct)
                VALUES (?,?,'1',?,1,?,1)
            """, [(rid, kind, kind, rid) for kind in ("anime", "char_m", "char_f")])

    publish(1, "2026-10", "seasonal", "2026-12-01")
    with open_v2(path) as con:
        con.execute("UPDATE ranking_run SET created_at='2026-12-15T21:05:43Z' WHERE run_id=1")
    fallback = get(client, "/api/aura/stage?period=weekly")
    board = get(client, "/api/heat/board?season=2026-10")
    assert fallback["indexedAt"] == board["indexedAt"] == "2026-12-16T05:05:43+08:00"
    assert fallback["capturedAt"] == board["capturedAt"] == "2026-12-01"
    assert fallback == get(client, "/api/aura/stage")
    assert fallback["period"] == "seasonal" and fallback["hasWeekly"] is False

    publish(2, "2026-07", "weekly", "2026-12-02")
    publish(3, "2026-10", "weekly", "2026-12-03")
    stage = get(client, "/api/aura/stage?period=weekly")
    assert stage["period"] == "weekly" and stage["hasWeekly"] is True
    assert stage["boardId"] == 3 and stage["seasons"] == ["2026-10"]
    assert stage["sourceNote"] == "基于近 7 天 B 站投稿视频统计"
    assert get(client, "/api/aura/stage")["hasWeekly"] is True
    for kind in ("anime", "male", "female"):
        board = get(client, "/api/heat/board", params=dict(season=stage["season"], type=kind, period="weekly"))
        assert board["boardId"] == stage["boardId"] and board["boardType"] == kind
        assert board["rows"][0]["score"] == stage["top15"][kind][0]["score"] == 3
        assert board["rows"][0]["historyPct"] == stage["top15"][kind][0]["historyPct"]
        assert board["rows"][0]["flags"] == stage["top15"][kind][0]["flags"]


def test_stage_percentile_cache(tmp_path):
    from backend.db_v2.v2_schema import init_v2_db, open_v2
    from backend.heat_index.repository import HeatIndexRepository

    path = tmp_path / "anime.db"
    init_v2_db(path)
    index = HeatIndexRepository(path)

    def publish(rid, season, scores):
        with open_v2(path) as con:
            con.execute("UPDATE ranking_run SET is_current=0 WHERE season=?", (season,))
            con.execute("""
                INSERT INTO ranking_run(run_id,season,period_type,period_key,as_of,half_days,algorithm_version,created_at)
                VALUES (?,?,'seasonal',?,'2026-12-15',7,'test','2026-12-15')
            """, (rid, season, season))
            con.executemany("""
                INSERT INTO ranking_entry(run_id,entity_type,entity_id,title,rank,score,season_pct)
                VALUES (?,'anime',?,'test',?,?,0)
            """, [(rid, str(i), i, value) for i, value in enumerate(scores, 1)])

    publish(1, "2026-10", [50])
    assert index.get_stage()["anime"][0]["historyPct"] == 1
    publish(2, "2026-07", [50, 20])
    assert index.get_stage()["anime"][0]["historyPct"] == .75
    publish(3, "2026-07", [90, 80])
    stage = index.get_stage()
    assert stage["anime"][0]["historyPct"] == 0
    assert stage["counts"] == {"anime": 1, "male": 0, "female": 0}


def test_cast_aliases_batched(tmp_path):
    from backend.db_v2.v2_schema import init_v2_db, open_v2
    from backend.web.routers.anime import cast

    path = tmp_path / "anime.db"
    init_v2_db(path)
    with open_v2(path) as con:
        con.execute("INSERT INTO anime(anime_id) VALUES (1)")
        con.executemany("INSERT INTO character(char_id,name_cn) VALUES (?,?)",
                        [(i, f"角色{i}") for i in range(1, 41)])
        con.executemany("INSERT INTO appearance(anime_id,char_id) VALUES (1,?)", [(i,) for i in range(1, 41)])
        con.executemany("""
            INSERT INTO alias(entity_type,entity_id,term,term_norm,origin,verdict)
            VALUES ('char',?,?,?,'manual',?)
        """, [("1", "甲", "a", "allow"), ("2", "乙", "b", "allow"),
              ("1", "屏蔽", "c", "allow"), ("1", "屏蔽", "c", "deny"), ("1", "丁", "d", "allow")])
        trace = []
        con.set_trace_callback(trace.append)
        people = cast(con, 1)
        con.set_trace_callback(None)
        assert len(people) == 40
        assert [r["aliases"] for r in people[:3]] == [["甲", "丁"], ["乙"], []]
        assert len([sql for sql in trace if sql.lstrip().upper().startswith("SELECT")]) == 2


def test_snapshot_batch_lookup_and_index(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from backend.db_v2.v2_schema import init_v2_db, open_v2
    from backend.heat_index import repository

    path = tmp_path / "anime.db"
    init_v2_db(path)
    with open_v2(path) as con:
        con.executemany("INSERT INTO anime(bgm_id) VALUES (?)", [(i,) for i in range(1, 21)])
        columns = [(r["name"], r["desc"]) for r in con.execute("PRAGMA index_xinfo(ix_curve_next30)") if r["key"]]
        assert columns == [("as_of", 0), ("model_version", 0), ("status", 0), ("p_next_30", 1), ("anime_id", 0)]
    trace = []

    @contextmanager
    def traced(db_path):
        with open_v2(db_path) as con:
            con.set_trace_callback(trace.append)
            yield con

    monkeypatch.setattr(repository, "open_v2", traced)
    index = repository.HeatIndexRepository(path)
    rows = [dict(bgm_id=i, p_total=.5, announced=0, status="pending") for i in range(1, 21)]
    assert index.upsert_curve_snapshots("2026-12-15", "test", rows, replace_batch=True) == 20
    assert len([sql for sql in trace if sql.lstrip().upper().startswith("SELECT")]) == 1


def test_profile_series(client, monkeypatch):
    from backend.web.routers.anime import service

    rows = get(client, "/api/heat/board?season=2026-10")["rows"]
    row = next(r for r in rows if r["bgmId"])
    points = {"day": [0, 10], "p": [0.4, 0.7]}
    monkeypatch.setattr(service, "detail_payload", lambda _: dict(
        series=points, start_date="2026-10-01", today_day=70, end_day=80, announce_day=0))
    path = f"/api/anime/{row['bgmId']}"
    data = get(client, path + "?include=series")
    assert data["series"] == dict(points, todayDay=70, endDay=80, announceDay=0, startDate="2026-10-01")
    season = data["heatHistory"][-1]["season"]
    board = get(client, "/api/heat/board", params={"season": season})
    latest = next(r for r in board["rows"] if r["animeId"] == row["animeId"])
    assert data["topVideos"] == latest["topVideos"]
    assert get(client, path)["series"] is None


def test_next30(client):
    rows = get(client, "/api/curve/list?sort=pNext30")["items"]
    assert [r["pNext30"] for r in rows] == [0.15, 0.1]
    assert rows[0]["windowProb"] == 0.18
    assert client.get("/api/curve/list?sort=invalid").status_code == 422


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


@pytest.mark.parametrize("sort, expected", [
    ("announceDate", [3, 4, 2, 1, 5, 6]),
    ("startDate", [1, 3, 4, 2, 6, 5]),
])
def test_curve_date_sort(client, tmp_path, monkeypatch, sort, expected):
    from backend.db_v2.v2_schema import init_v2_db, open_v2

    path = tmp_path / "dates.db"
    init_v2_db(path)
    monkeypatch.setattr(repo, "db_path", path)
    early, late = "2026-01-01", "2026-12-10"
    # bgm_id, start_date, announce_date, p_total
    rows = [(1, late, early, .9), (2, early, late, .3), (3, early, late, .6),
            (4, early, late, .6), (5, None, "", .99), (6, "", None, .99)]
    with open_v2(path) as con:
        con.executemany("INSERT INTO anime(bgm_id, start_date) VALUES (?, ?)", [r[:2] for r in rows])
    repo.upsert_curve_snapshots("2026-12-15", "test", [
        dict(bgm_id=bid, announce_date=ann, p_total=prob, announced=1, status="announced")
        for bid, _, ann, prob in rows
    ])
    data = get(client, "/api/curve/list", params=dict(status="announced", sort=sort))
    assert [r["bgmId"] for r in data["items"]] == expected


def test_curve_season(client):
    path = "/api/curve/list"
    row = get(client, path)["items"][0]
    with database(repo.db_path) as con:
        season = con.execute("SELECT season FROM anime WHERE anime_id=?", (row["animeId"],)).fetchone()[0]
    params = dict(q=row["bgmId"], season=season)
    assert get(client, path, params=params)["total"] == 1
    params["season"] = "1900-01"
    assert get(client, path, params=params)["total"] == 0
    assert client.get(path, params={"season": "2026-02"}).status_code == 400


def test_curve(client):
    windows = get(client, "/api/curve/windows?limit=5")["items"]
    assert [w["windowProb"] for w in windows] == [0.2, 0.18]
    assert [w["status"] for w in windows] == ["pending", "pending"]
    assert {"nameCn", "studio", "endDate"} <= windows[0].keys()
    assert all(not w["announced"] and 0 <= w["windowProb"] <= 1 for w in windows)
    data = get(client, "/api/curve/list?status=pending&sort=pNext90&year=&limit=3")
    assert len(data["items"]) == data["total"] == 2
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
    monkeypatch.setattr(db, "TRAFFIC_DB", str(tmp_path / "traffic.db"))
    for path in ("session", "traffic"):
        url = "/api/admin/" + path
        assert client.get(url).status_code == 401
        assert client.get(url, headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert get(client, url, headers={"Authorization": "Bearer test-token"})
    assert client.get("/api/admin/session?token=test-token").status_code == 401
    headers = {"Authorization": "Bearer test-token"}
    for method, path in (("POST","index/rebuild"), ("POST","jobs"), ("DELETE","jobs/42"),
                         ("POST","aliases/sync"), ("GET","catalog"), ("GET","health")):
        assert client.request(method, "/api/admin/" + path, headers=headers).status_code in (404, 405)
    assert client.get("/api/heat?force=1&anime_id=1", headers=headers).status_code == 403


def test_traffic(client, monkeypatch, tmp_path):
    monkeypatch.setenv("ANIHEAT_ADMIN_TOKEN", "test-token")
    monkeypatch.setattr(db, "TRAFFIC_DB", str(tmp_path / "traffic.db"))
    headers = {"Authorization": "Bearer test-token"}
    now = timeutil.parse("2026-12-16T23:57:00+08:00")
    monkeypatch.setattr(timeutil, "now", lambda: now)
    monkeypatch.setattr(timeutil, "ts", lambda: now.timestamp())
    def post(**values):
        payload = dict(visitor="a"*32, device="mobile", page="home", season="2026-10")
        return client.post("/api/views", json=payload | values)
    assert post(source="example.com").status_code == 204
    assert post(page="admin").status_code in (400,422)
    assert post(source="a.com/secret").status_code in (400,422)
    now = timeutil.parse("2026-12-17T00:02:00+08:00")
    assert post(page="detail", bgmId=513345, season=None).status_code == 204
    assert post(visitor="b"*32).status_code == 204
    now = timeutil.parse("2026-12-17T00:32:00+08:00")
    assert post().status_code == 204
    url = "/api/admin/traffic"
    data = get(client, url, headers=headers)
    assert data["total"] == dict(views=4, sessions=3, visitors=2)
    assert len(data["trend"]) == 7 and data["active"] == 1
    assert data["seasons"][0]["views"] == 3 and data["anime"][0]["bgmId"] == 513345
    assert len(data["recent"]) == 2 and "visitor" not in data["recent"][0]
    assert data["recent"][0]["actions"] == 3
    for page in ("home", "male", "female", "anime"):
        assert post(page=page).status_code == 204
    assert post(page="character", season=None).status_code == 400
    for _ in range(2):
        assert post(page="character", season=None, charId=7592).status_code == 204
    data = get(client, url, headers=headers)
    assert data["total"] == dict(views=5, sessions=3, visitors=2)
    group = data["recent"][0]
    assert group["actions"] == 9 and group["views"] == 4
    log = f"/api/admin/activity?anchor={group['id']}&start={data['start']}&end={data['end']}"
    assert client.get(log).status_code in (401,403)
    items = get(client, log, headers=headers)["items"]
    assert len(items) == 9 and items[0]["title"] and not items[0]["counted"]
    assert items[1]["counted"] and items[-2]["title"]
    assert get(client, log+"&before="+str(items[1]["id"]), headers=headers)["items"] == items[2:]
    assert get(client, url+"?period=yesterday", headers=headers)["total"]["views"] == 1
    assert get(client, url+"?period=all", headers=headers)["start"] == "2026-12-16"
    assert client.get(url+"?period=custom&start=2026-12-17&end=2026-12-16", headers=headers).status_code == 400


def test_traffic_migration(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "TRAFFIC_DB", str(tmp_path / "old.db"))
    with closing(sqlite3.connect(db.TRAFFIC_DB)) as con:
        con.executescript(db.TRAFFIC_SCHEMA + "PRAGMA user_version=1;")
        con.executemany("""INSERT INTO page_view(at,day,visitor,session,page,season,source,device)
                        VALUES(?,'2026-12-17',?,'s',?,'2026-10','direct','mobile')""",
                        [(0,'a','home'), (1,'b','home'), (1799,'a','male'), (1800,'a','female')])
        con.commit()
    for _ in range(2):
        with closing(db.traffic()) as con:
            assert con.execute("SELECT visitor,counted FROM page_view ORDER BY id").fetchall() == [
                ('a',1), ('b',1), ('a',0), ('a',1)]


def test_cover_store(client, monkeypatch):
    from backend.web import cover_store

    with database(repo.db_path) as con:
        aid, miss = [r[0] for r in con.execute(
            "SELECT anime_id FROM anime WHERE trim(cover_url)<>'' ORDER BY anime_id LIMIT 2")]
    from io import BytesIO
    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (40, 60)).save(buffer, format="PNG")
    image = buffer.getvalue()
    fetch = Mock(return_value=("image/png", image, 40, 60))
    monkeypatch.setattr(cover_store, "_download", fetch)
    path = f"/api/cover/{aid}"
    first = client.get(path)
    assert first.status_code == 200 and first.content == image
    assert first.headers["cache-control"] == "public, max-age=0, must-revalidate"
    assert first.headers["content-type"] == "image/png"
    assert client.get(path).content == image
    cached = client.get(path, headers={"If-None-Match": first.headers["etag"]})
    assert cached.status_code == 304 and not cached.content
    assert fetch.call_count == 1
    assert cover_store.localize([dict(anime_id=aid, cover_url="https://s4.anilist.co/a.jpg")])[0]["cover_url"] == path
    assert cover_store.localize([dict(char_id=1, cover_url="https://s4.anilist.co/c.jpg")], character=True)[0]["cover_url"] == "/api/cover/character/1"
    assert cover_store.localize([dict(anime_id=aid, cover_url=None)])[0]["cover_url"] is None
    fetch.side_effect = TimeoutError()
    for _ in range(2):
        assert client.get(f"/api/cover/{miss}").status_code == 404
    assert client.get("/api/cover/9223372036854775807").status_code == 404
    assert fetch.call_count == 2
    with database(cover_store.store_path()) as con:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert con.execute("SELECT width FROM cover_asset WHERE anime_id=?", (aid,)).fetchone()[0] == 40


@pytest.mark.parametrize("url", ["http://lain.bgm.tv/a", "https://s4.anilist.co.example.org/x",
                                  "https://s4.anilist.co@localhost/x", "https://api.bgm.tv:81/"])
def test_cover_rejects_untrusted_source(url):
    from backend.web.cover_store import _download

    with pytest.raises(ValueError):
        _download(url)


def test_forecast_context():
    from backend.web.routers.anime import forecast_context

    meta = dict(bgm_id=1, mal_id=2, start_date="2026-10-01", airing_status="RELEASING")
    assert forecast_context(meta, None)["forecast_state"] == "airing_no_end_date"
    assert forecast_context({}, None)["forecast_state"] == "missing_metadata"
    assert forecast_context(meta, dict(status="completed"))["forecast_state"] == "completed"
    assert forecast_context(meta, dict(status="announced"))["forecast_state"] == "announced"
    for source, state in (("model", "ready"), ("prior_only", "prior_only")):
        curve = dict(status="pending", prediction_source=source, p_remain=0.0)
        assert forecast_context(meta, curve)["forecast_state"] == state


def test_atomic_curve_publication(tmp_path, monkeypatch):
    from backend.db_v2.v2_schema import init_v2_db, open_v2
    from backend.heat_index.repository import HeatIndexRepository
    from kizashi.inference import service as runtime

    path = tmp_path / "anime.db"
    init_v2_db(path)
    with open_v2(path) as con:
        con.execute("INSERT INTO anime(anime_id,bgm_id) VALUES (1,101),(2,102)")
    monkeypatch.setattr(runtime, "ANIME_DB", path)
    monkeypatch.setattr(runtime, "_load_by_bgm", lambda: {})
    service = runtime.CurveService()
    index = HeatIndexRepository(db_path=path)
    item = dict(bgm_id=101, completed=False, announced=False, announce_date=None, p_total=.8,
                p_start=.8, p_remain=.6, today_day=1, start_date="2026-01-01", end_date="2026-01-02",
                prediction_source="model", forecast=dict(p_remain=.6, p_next_30=.2, p_next_90=.3,
                window_prob=.25, window_start="2026-02-01", window_end="2026-03-02"))
    done = dict(item, bgm_id=102, completed=True, p_remain=None)
    result = dict(today="2026-01-02", items=[item, done], series=[[.8, .6], [.8, .6]])
    service._publish(result, "first")
    snapshot = index.get_curve_snapshot(101)
    detail = service.detail_payload(101)
    for key in ("generation_id", "as_of", "model_version", "prediction_source", "p_remain"):
        assert snapshot[key] == detail[key]
    assert snapshot["p_next_30"] == .2
    finished = index.get_curve_snapshot(102)
    assert finished["status"] == "completed" and service.detail_payload(102)["series"]["day"] == []
    assert all(finished[k] is None for k in ("p_remain", "p_next_30", "p_next_90", "window_prob",
                                             "window_start", "window_end"))
    broken = dict(result, items=[item, dict(done, bgm_id=999)])
    with pytest.raises(KeyError):
        service._publish(broken, "failed")
    assert service.key == index.get_curve_snapshot(101)["generation_id"] == "first"
    service._publish(dict(result, items=[item], series=[[.8, .6]]), "second")
    assert index.get_curve_snapshot(102) is None and service.detail_payload(102) is None
