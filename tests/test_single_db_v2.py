"""单库集成验证。仅使用 tmp_path，关闭后台调度和网络请求。"""
import asyncio
import sqlite3
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from backend.db_v2 import kizashi_queries
from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.heat import AliasResolver, HeatStore
from backend.heat.models import BoardResult, ScoredEntry, TopVideoEvidence
from backend.heat_index.repository import HeatIndexRepository
from backend.lib import db
from backend.version import DB_SCHEMA_VERSION, HEAT_ALGO
from backend.web.app import create_app
from backend.web.shared import repo
from kizashi.inference import build, service


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / "anime.db"
    init_v2_db(path)
    with open_v2(path) as con:
        con.executescript("""
            INSERT INTO ip(ip_id,name_cn,source_type) VALUES ('ip:z','星海','漫画');
            INSERT INTO anime(anime_id,bgm_id,mal_id,ip_id,name_cn,name_jp,season,start_date,
                              end_date,studio,tags,cover_url)
            VALUES (7,701,99,'ip:z','星海','星海JP','2026-07','2026-07-01T00:00:00',
                    '2026-09-30','A、B','["科幻"]',' cover ');
            INSERT INTO anime(anime_id,mal_id,name_cn,start_date,end_date)
            VALUES (8,100,'未绑定','2026-07-01','2026-09-30');
            INSERT INTO sequel_label(anime_id,status) VALUES (7,'unannounced');
            INSERT INTO anime_metric_snapshot(anime_id,captured_at,source,mal_score,mal_members,quality)
            VALUES (7,'2026-09-01','mal',8.5,100,'measured');
            INSERT INTO anime_metric_snapshot(anime_id,captured_at,source,bgm_votes,quality)
            VALUES (7,'2026-09-02','bgm',0,'measured');
            INSERT INTO character(char_id,name_cn,gender,cover_url) VALUES (4,'小星','F','https://s4.anilist.co/c4.jpg');
            INSERT INTO appearance(anime_id,char_id,bgm_relation) VALUES (7,4,'主角');
        """)
    HeatStore(path).append_ip_heat("ip:z", 321)
    return path


def test_incomplete_schema_is_rejected(catalog):
    with open_v2(catalog) as con:
        con.execute("ALTER TABLE curve_snapshot DROP COLUMN generation_id")
    with pytest.raises(ValueError, match="generation_id"):
        init_v2_db(catalog)
    with open_v2(catalog, readonly=True) as con:
        assert "generation_id" not in {r[1] for r in con.execute("PRAGMA table_info(curve_snapshot)")}


def test_health_check_groups_gaps_and_checks_board_links(catalog, monkeypatch, capsys):
    from scripts.maintenance import health_check

    config = catalog.with_suffix(".json")
    config.write_text('{"ban_pool_groups":{"groups":[]},"bili_heat_overrides":{"banned":[]}}')
    monkeypatch.setattr(health_check, "SETTLED_JSON", config)
    monkeypatch.setattr(health_check, "bans", lambda: {})
    with open_v2(catalog) as con:
        con.executescript("""
            UPDATE anime SET name_jp='星海JP', mal_id=101, in_kizashi=0 WHERE anime_id=8;
            INSERT INTO anime_metric_snapshot(anime_id,captured_at,source,mal_members,quality)
            VALUES (8,'2026-09-01','mal',10,'observed'),(8,'2026-09-02','mal',12,'observed');
            INSERT INTO ranking_run(run_id,season,period_type,period_key,as_of,half_days,algorithm_version,created_at)
            VALUES (1,'2026-07','seasonal','2026-07','2026-09-01',7,'test','2026-09-01');
            INSERT INTO ranking_entry(run_id,entity_id,anime_id,title,rank,score,season_pct)
            VALUES (1,'7',7,'星海',1,10,1),(1,'8',8,'另一译名',2,8,0);
            INSERT INTO ranking_top_video(run_id,entity_id,position,bvid,title,contribution,contrib_pct)
            VALUES (1,7,1,'BV1','片段',1,1),(1,9,1,'BV2','片段',1,1);
        """)
        assert health_check._check(con) == 1
        output = capsys.readouterr().out
        assert "1 条代表视频缺少榜单条目" in output
        assert "同榜日文名重复「星海JP」" in output
        assert "模型样本外 1 部作品有 mal_id，缺 mal_score" in output
        con.execute("DELETE FROM ranking_top_video WHERE entity_id=9")
        assert health_check._check(con) == 0


def test_kizashi_single_db(catalog, monkeypatch):
    with db.read_only(catalog) as con:
        assert db.is_v2(con)
        assert [r[1] for r in con.execute("PRAGMA database_list")] == ["main"]
        assert not con.execute("SELECT 1 FROM sqlite_temp_master WHERE type='view'").fetchone()
        assert {r["anime_id"] for r in kizashi_queries.load_kizashi_inference_rows(con)} == {7, 8}
        assert [r["anime_id"] for r in kizashi_queries.load_kizashi_training_rows(con)] == [7]
    base = dict(bgm_id=701, mal_id=99, name_cn="星海", name_jp="星海JP",
                start_date="2026-07-01", end_date="2026-09-30",
                s2_announce_date=None, status="unannounced")
    assert build.load_rows(catalog) == [base]
    assert build.load_train_rows(catalog) == [dict(
        base, anime_drive="C", mal_member=100, mal_score=8.5, source="漫画",
        studio=["A", "B"], streaming=[], tags=["科幻"], pixiv_illusts=0, bili_heat=321.0)]
    monkeypatch.setattr(service, "_ANIME_DB", catalog)
    monkeypatch.setattr(service, "_BY_BGM", None)
    monkeypatch.setattr(service, "_BY_BGM_MTIME", None)
    extra = service._load_by_bgm()[701]
    assert extra.keys() == service._EXTRA_EMPTY.keys()
    assert (extra["mal_score"], extra["bgm_votes"], extra["tags"]) == (8.5, 0, ["科幻"])


def test_alias_board_and_web(catalog, monkeypatch):
    store = HeatStore(catalog)
    store.save_alias("ip", "ip:z", "禁用词", verdict="deny")
    client = AsyncMock()
    client.search_bangumi_media.return_value = [
        dict(title="禁用词", org_title="星海JP"), dict(title="星海动画", org_title="星海JP")]
    resolver = AliasResolver(store, client)
    monkeypatch.setattr(resolver, "_redirects", AsyncMock(return_value=(None, [])))
    target, = store.load_season_targets("2026-07")
    assert asyncio.run(resolver.resolve(target)).primary_name == "星海动画"
    assert [a["term"] for a in store.list_aliases("anime", 7)] == ["星海动画"]
    entry = ScoredEntry(7, 701, "ip:z", "星海", 10, 1, 1.0, 1, 1)
    store.publish_board(BoardResult("2026-07", "seasonal", "2026-10-01", 90, HEAT_ALGO,
                                    [entry], {}, {}))
    index = HeatIndexRepository(db_path=catalog)
    index.upsert_curve_snapshots("2026-10-01", "test", [
        dict(bgm_id=701, ip_id="ip:z", announced=0, status="pending", p_total=0.8,
             p_remain=0.6, window_prob=0.2, window_start="2026-10-02", window_end="2026-10-31"),
        dict(anime_id=8, announced=0, status="pending", p_total=0.3)])
    assert index.get_board("2026-07")["rows"][0]["p_remain"] == 0.6
    monkeypatch.setattr(repo, "db_path", catalog)
    monkeypatch.setenv("ANIHEAT_ADMIN_TOKEN", "test-token")
    with TestClient(create_app(enable_background=False)) as web:
        web.headers["Authorization"] = "Bearer test-token"
        health = web.get("/api/admin/health").json()
        assert health["dbSchemaVersion"] == DB_SCHEMA_VERSION
        assert health["stats"]["modelCount"] == 2
        assert web.get("/api/admin/catalog?season=2026-07").json()["rows"][0]["bgmId"] == 701
        assert web.get("/api/admin/catalog/chars?ids=701").json()["rows"][0]["charId"] == 4
        assert web.get("/api/heat/board?season=2026-07").json()["rows"][0]["coverUrl"] == "/api/cover/7?preview=1"
        assert web.get("/api/heat?anime_id=7").json()["heat"] == 321
        assert web.get("/api/search", params={"q": "星海动画"}).json()["anime"][0]["animeId"] == 7
        assert not web.get("/api/search", params={"q": "禁用词"}).json()["ips"]
        profile = web.get("/api/anime/701").json()
        assert profile["anime"]["malScore"] == 8.5 and profile["ip"]["biliHeat"] == 321
        assert profile["curve"]["animeId"] == 7 and profile["characters"][0]["role"] == "主角"
        assert web.get("/api/anime/8").json()["curve"]["bgmId"] is None
        curves = web.get("/api/curve/list?year=2026&q=701").json()
        assert curves["total"] == 1 and curves["items"][0]["animeId"] == 7
        assert web.get("/api/curve/windows").json()["items"][0]["nameCn"] == "星海"


def test_three_boards_share_run_and_rollback(catalog, monkeypatch):
    with open_v2(catalog) as con:
        con.execute("INSERT INTO character(char_id,name_cn,gender,cover_url) VALUES (7,'小海','M','https://s4.anilist.co/c7.jpg')")
        indexes = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert con.execute("SELECT is_sensitive FROM anime WHERE anime_id=7").fetchone()[0] == 0
        assert not indexes.intersection({"ix_alias_entity", "ix_metric_time"})

    store = HeatStore(catalog)
    index = HeatIndexRepository(db_path=catalog)
    monkeypatch.setattr(repo, "db_path", catalog)
    runs = {}
    for period, score in (("seasonal", 90), ("weekly", 7)):
        def entry(title, cid=None):
            video = TopVideoEvidence(period + title, title, "UP", 1, 100, 1, score, 1)
            return ScoredEntry(7, 701, "ip:z", title, score, 1, 1., 1, 1, char_id=cid, top_videos=(video,))

        result = BoardResult("2026-07", period, "2026-09-01", score, HEAT_ALGO, [entry("星海")], {}, {})
        male, female = entry("小海", 7), entry("小星", 4)
        runs[period] = store.publish_board(result, males=[male], females=[female])
        with pytest.raises(ValueError, match="char_id"):
            store.publish_board(result, males=[male], females=[replace(female, char_id=None)])
        if period == "seasonal":
            with monkeypatch.context() as patch:
                def fail_sync(con, males, females):
                    assert con.in_transaction
                    raise RuntimeError("sync failed")

                patch.setattr(store, "sync_appearances_from_heat", fail_sync)
                with pytest.raises(RuntimeError, match="sync failed"):
                    store.publish_board(result, males=[male], females=[female])
        boards = index.get_boards("2026-07", period)
        for kind, title in (("anime", "星海"), ("male", "小海"), ("female", "小星")):
            row, = boards[kind]
            assert row["board_id"] == runs[period]
            assert row["top_videos"][0]["bvid"] == period + title

    with TestClient(create_app(enable_background=False)) as web:
        for period, rid in runs.items():
            for cid, gender, name in ((7, "M", "小海"), (4, "F", "小星")):
                trend = web.get("/api/heat/trend", params={"charId": cid, "period": period}).json()
                point, = trend["rows"]
                assert (point["charId"], point["gender"], point["bgmId"]) == (cid, gender, 701)
                assert point["coverUrl"] == f"/api/cover/character/{cid}"
                assert point["topVideos"][0]["bvid"] == period + name
                assert point["topVideos"][0]["runId"] == rid
            for kind in ("anime", "male", "female"):
                response = web.get("/api/heat/board", params=dict(season="2026-07", type=kind, period=period))
                assert response.status_code == 200, response.text
                data = response.json()
                assert data["boardId"] == rid
                assert data["rows"][0]["topVideos"][0]["runId"] == rid

    store.publish_board(replace(result, period_type="seasonal"))
    assert index.get_board("2026-07", "male")["rows"] == []
    assert index.get_board("2026-07", "female")["rows"] == []
    assert index.get_board("2026-07", "male", "weekly")["board_id"] == runs["weekly"]


def test_seasonal_pruning_and_weekly_history(catalog):
    store = HeatStore(catalog)
    video = TopVideoEvidence("BV1", "星海", "UP", 1, 100, 1, 90, 1)
    entry = ScoredEntry(7, 701, "ip:z", "星海", 90, 1, 1., 1, 5, top_videos=(video,))
    result = BoardResult("2026-07", "seasonal", "2026-09-01", 90, HEAT_ALGO, [entry], {}, {})
    store.publish_board(result)
    other = store.publish_board(replace(result, season="2026-04"))
    weekly = replace(result, period_type="weekly")
    week1 = store.publish_board(weekly)
    week2 = store.publish_board(replace(weekly, as_of="2026-09-08"))
    latest = store.publish_board(result)

    def snapshot(con):
        return {table: [tuple(r) for r in con.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in ("ranking_run", "ranking_entry", "ranking_top_video", "appearance")}

    with open_v2(catalog) as con:
        before = snapshot(con)
        assert dict(con.execute("SELECT run_id, is_current FROM ranking_run")) == {
            other: 1, week1: 0, week2: 1, latest: 1,
        }
        for table in ("ranking_entry", "ranking_top_video"):
            assert [r[0] for r in before[table]] == [other, week1, week2, latest]
        assert not con.execute("PRAGMA foreign_key_check").fetchall()
        con.execute("INSERT INTO character(char_id,name_cn,gender,cover_url) VALUES (7,'小海','M','https://s4.anilist.co/c7.jpg')")
        con.execute("""
            CREATE TRIGGER fail_cleanup AFTER DELETE ON ranking_run BEGIN
                SELECT RAISE(ABORT, 'cleanup failed');
            END
        """)

    with pytest.raises(sqlite3.IntegrityError, match="cleanup failed"):
        store.publish_board(result, males=[replace(entry, title="小海", char_id=7)], females=[])
    with open_v2(catalog, readonly=True) as con:
        assert snapshot(con) == before


def test_profile_metrics_and_unranked_character(catalog, monkeypatch):
    monkeypatch.setattr(repo, "db_path", catalog)
    with open_v2(catalog) as con:
        con.execute("""UPDATE anime SET director='监督甲', broadcast_slot='23:00',
                       broadcast_day=3, airing_status='FINISHED' WHERE anime_id=7""")
        con.execute("""INSERT INTO anime_metric_snapshot
                       (anime_id,captured_at,source,anilist_popularity,anilist_favourites,quality)
                       VALUES (7,'2026-09-03','anilist',4321,0,'measured')""")
    with TestClient(create_app(enable_background=False)) as web:
        anime = web.get("/api/anime/701").json()["anime"]
        assert (anime["anilistPopularity"], anime["anilistFavourites"]) == (4321, 0)
        assert (anime["director"], anime["broadcastSlot"], anime["broadcastDay"]) == ("监督甲", "23:00", "3")
        assert anime["airingStatus"] == "FINISHED"
        result = web.get("/api/heat/trend?charId=4").json()
        assert not result["rows"] and result["work"]["bgmId"] == 701
        assert result["work"]["coverUrl"] == "/api/cover/character/4"


def test_anilist_cover_sync(catalog, monkeypatch):
    from backend.web import cover_store as covers
    from unittest.mock import Mock

    monkeypatch.setattr(repo, "db_path", catalog)
    primary = "https://s4.anilist.co/xl.jpg"
    fallback = "https://lain.bgm.tv/8.jpg"
    with open_v2(catalog) as con:
        con.execute("UPDATE anime SET cover_url=? WHERE anime_id=8", (fallback,))
        con.execute("INSERT INTO anime(anime_id,cover_url) VALUES(9,'https://lain.bgm.tv/no_icon_subject.png')")
    monkeypatch.setattr(covers, "_anilist_urls", lambda ids: {99: primary})
    download = Mock(return_value=("image/jpeg", b"jpeg", 400, 600))
    monkeypatch.setattr(covers, "_download", download)
    assert covers.sync_anilist("2026-07") == {"anilist": 1}
    assert covers.sync_anilist() == {"anilist": 1, "fallback": 1, "missing": 1}
    assert download.call_count == 2
    with open_v2(catalog, readonly=True) as con:
        assert tuple(con.execute("SELECT cover_url,mal_id FROM anime WHERE anime_id=7").fetchone()) == (primary, 99)
        assert con.execute("SELECT cover_url FROM anime WHERE anime_id=8").fetchone()[0] == fallback
    monkeypatch.setattr(covers, "_anilist_urls", lambda ids: {99: primary + "?v=2"})
    download.side_effect = TimeoutError()
    assert covers.sync_anilist(force=True) == {"retained": 2, "missing": 1}
    assert download.call_count == 4
    assert covers.get_asset(7)[1] == b"jpeg"
    with open_v2(catalog, readonly=True) as con:
        assert con.execute("SELECT cover_url FROM anime WHERE anime_id=7").fetchone()[0] == primary


def test_anilist_cover_pages_and_retry(monkeypatch):
    from backend.web import cover_store as covers
    from unittest.mock import Mock

    slow = Mock(status_code=429, headers={"Retry-After": "7"})
    def page(items, more=False):
        response = Mock(status_code=200)
        response.json.return_value = {"data": {"Page": {"media": items, "pageInfo": {"hasNextPage": more}}}}
        return response

    post = Mock(side_effect=[slow, page([dict(idMal=1, popularity=2, coverImage={"extraLarge": "a"})], True),
                             page([dict(idMal=1, popularity=10, coverImage={"extraLarge": "b"})]),
                             page([dict(idMal=51, popularity=1, coverImage=None)])])
    sleep = Mock()
    monkeypatch.setattr(covers.requests, "post", post)
    monkeypatch.setattr(covers.time, "sleep", sleep)
    assert covers._anilist_urls(list(range(1, 52))) == {1: "b"}
    variables = [call.kwargs["json"]["variables"] for call in post.call_args_list]
    assert [len(v["ids"]) for v in variables] == [50, 50, 50, 1]
    assert [v["page"] for v in variables] == [1, 1, 2, 1]
    sleep.assert_any_call(7)
