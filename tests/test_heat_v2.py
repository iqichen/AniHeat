"""Unit and persistence tests for the clean-room V2 Bilibili heat engine (backend/heat)."""
from __future__ import annotations

import asyncio
import math
from datetime import date, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.heat.character import CharacterHeatEngine
from backend.heat.engine import HeatEngine
from backend.heat.models import AliasProfile, AnimeTarget, BoardResult, VideoRecord
from backend.heat.scoring import (
    ALGORITHM_VERSION,
    SEASONAL_HALF_DAYS,
    WEEKLY_HALF_DAYS,
    derive_search_terms,
    extract_movie_signals,
    score_season_pool,
)
from backend.heat.store import HeatStore
from backend.heat_index.repository import HeatIndexRepository
from backend.lib import timeutil


def _target(anime_id: int, title: str, ip_id: str = "ip:1", bgm_id: int | None = None,
            ip_name: str = "", terms: tuple[str, ...] | None = None,
            is_fm: bool = False) -> AnimeTarget:
    ip_name = ip_name or title
    return AnimeTarget(
        anime_id=anime_id,
        bgm_id=bgm_id,
        ip_id=ip_id,
        ip_name=ip_name,
        title=title,
        name_jp="",
        anime_type="剧场版" if is_fm else "TV",
        start_date="2026-07-01",
        season="2026-07",
        is_franchise_movie=is_fm,
        search_terms=terms or (title,),
        movie_signals=extract_movie_signals(title, ip_name) if is_fm else (),
    )


def _vid(bvid: str, mid: int, play: int, pubdate: int, title: str = "测试视频",
         like: int | None = None, favorites: int | None = None,
         danmaku: int | None = None, reply: int | None = None,
         duration: str = "3:00", coef: float = 1.0, split: float = 1.0) -> VideoRecord:
    return VideoRecord(
        bvid=bvid,
        mid=mid,
        author=f"up_{mid}",
        title=title,
        tags=("动画",),
        pubdate=pubdate,
        play=play,
        like=int(play * 0.05) if like is None else like,
        favorites=int(play * 0.02) if favorites is None else favorites,
        danmaku=int(play * 0.005) if danmaku is None else danmaku,
        reply=int(play * 0.002) if reply is None else reply,
        duration=duration,
        coef=coef,
        split=split,
    )


def test_single_video_never_zeros_and_l2_splitting_invariance():
    now = 1_780_000_000
    t1 = _target(1, "单视频番", ip_id="ip:1")
    t2 = _target(2, "单UP拆10条", ip_id="ip:2")
    t3 = _target(3, "10UP各1条", ip_id="ip:3")

    # Identical baseline rates so Q_i == 1.0 for every video
    baseline = {"p0": 1000.0, "rates": {"like": 0.05, "favorites": 0.02, "danmaku": 0.005, "reply": 0.002}}
    v_single = [_vid("BV1", mid=10, play=1_000_000, pubdate=now, title="单视频番神回")]
    v_split = [_vid(f"BV2_{i}", mid=20, play=100_000, pubdate=now, title="单UP拆10条") for i in range(10)]
    v_diverse = [_vid(f"BV2_{i}", mid=30 + i, play=100_000, pubdate=now, title="10UP各1条") for i in range(10)]

    entries, _ = score_season_pool(
        [t1, t2, t3],
        {1: v_single, 2: v_split, 3: v_diverse},
        half_days=WEEKLY_HALF_DAYS,
        eval_ts=now,
        baseline=baseline,
    )
    by_id = {e.anime_id: e for e in entries}

    # Single video must be strictly positive (fixes V1 25% cap bug)
    assert by_id[1].score == pytest.approx(1000.0, rel=1e-3)
    # Same UP splitting 1x1M into 10x100k gives EXACTLY the same score!
    assert by_id[2].score == pytest.approx(by_id[1].score, rel=1e-3)
    # 10 distinct UPs with 100k each beat 1 UP with 1M by sqrt(10)
    assert by_id[3].score == pytest.approx(1000.0 * math.sqrt(10), rel=1e-3)
    # Exact video contribution back-projection sums to 100%
    assert sum(tv.contribution for tv in by_id[1].top_videos) == pytest.approx(by_id[1].score, rel=1e-6)


def test_cauchy_time_kernel_and_noise_filters():
    now = 1_780_000_000
    day = 86400
    t_a = _target(1, "咒术回战", ip_id="ip:a")
    t_b = _target(2, "达尔文事变", ip_id="ip:b")
    baseline = {"p0": 1000.0, "rates": {"like": 0.05, "favorites": 0.02, "danmaku": 0.005, "reply": 0.002}}

    # 9-day-old 1M viral MAD vs 1-day-old 100k video (H=7)
    v_9d = _vid("BV9", mid=1, play=1_000_000, pubdate=now - 9 * day, title="咒术回战神回")
    v_1d = _vid("BV1", mid=2, play=100_000, pubdate=now - 1 * day, title="达尔文事变新二创")
    entries, _ = score_season_pool([t_a, t_b], {1: [v_9d], 2: [v_1d]}, half_days=7.0, eval_ts=now, baseline=baseline)
    by_id = {e.anime_id: e for e in entries}
    # 9-day 1M retains 1/(1+(9/7)^2) = 37.7% -> ~377 > 1-day 100k (~310)
    assert by_id[1].score > by_id[2].score

    # Title-dominance anti-tag-spam + compilation downweight
    v_spam = _vid("BVspam", mid=3, play=1_000_000, pubdate=now, title="达尔文事变究竟有多逆天")
    v_comp = _vid("BVcomp", mid=4, play=1_000_000, pubdate=now, title="2026年7月新番导视合集 咒术回战")
    e_noise, _ = score_season_pool([t_a, t_b], {1: [v_spam, v_comp], 2: []}, half_days=90.0, eval_ts=now, baseline=baseline)
    assert e_noise[0].score < 450.0  # 150 + 250 = 400 << 2000


def test_franchise_movie_search_terms():
    terms = derive_search_terms("新剧场版 银魂 -吉原大炎上-", "银魂", (), (), is_franchise_movie=True)
    assert "银魂" not in terms
    assert any("吉原大炎上" in t for t in terms)
    assert any("剧场版" in t for t in terms)


def test_store_nullable_bgm_id_publish_wow_and_ip_snapshot(tmp_path):
    anime_db = tmp_path / "anime.db"
    init_v2_db(anime_db)
    with open_v2(anime_db) as con:
        con.execute("INSERT INTO ip(ip_id, name_cn, updated_at) VALUES ('ip:a', '原创番A', '2026-07-01')")
        con.execute("INSERT INTO ip(ip_id, name_cn, updated_at) VALUES ('ip:b', '热门番B', '2026-07-01')")
        # Anime 1 has bgm_id=NULL (pure v2.1 surrogate PK!)
        con.execute(
            "INSERT INTO anime(anime_id, bgm_id, ip_id, name_cn, name_jp, season, start_date, type, updated_at) "
            "VALUES (101, NULL, 'ip:a', '原创番A', 'OriginalA', '2026-07', '2026-07-02', 'TV', '2026-07-01')"
        )
        con.execute(
            "INSERT INTO anime(anime_id, bgm_id, ip_id, name_cn, name_jp, season, start_date, type, updated_at) "
            "VALUES (102, 555555, 'ip:b', '热门番B', 'HotB', '2026-07', '2026-07-03', 'TV', '2026-07-01')"
        )
    store = HeatStore(db_path=anime_db)
    targets = store.load_season_targets("2026-07")
    assert {t.anime_id for t in targets} == {101, 102}
    assert any(t.anime_id == 101 and t.bgm_id is None for t in targets)

    # Publish weekly run 1 then weekly run 2 with swapped order -> verifies WoW rank_delta
    now = 1_783_000_000
    e1, base1 = score_season_pool(
        targets,
        {101: [_vid("BVa1", 1, 100_000, now, "原创番A")], 102: [_vid("BVb1", 2, 400_000, now, "热门番B")]},
        half_days=WEEKLY_HALF_DAYS, eval_ts=now,
    )
    store.publish_board(BoardResult("2026-07", "weekly", "2026-07-08T00:00:00+08:00", 7.0, ALGORITHM_VERSION, e1, base1, {}))

    e2, base2 = score_season_pool(
        targets,
        {101: [_vid("BVa2", 1, 900_000, now, "原创番A爆火")], 102: [_vid("BVb1", 2, 200_000, now, "热门番B")]},
        half_days=WEEKLY_HALF_DAYS, eval_ts=now,
    )
    store.publish_board(BoardResult("2026-07", "weekly", "2026-07-15T00:00:00+08:00", 7.0, ALGORITHM_VERSION, e2, base2, {}))

    board = HeatIndexRepository(db_path=anime_db).get_board("2026-07", period="weekly")
    assert board is not None
    assert board["rows"][0]["anime_id"] == 101
    assert board["rows"][0]["rank_delta"] == 1  # jumped from #2 to #1
    assert "RISING" in board["rows"][0]["flags"] or "BREAKOUT" in board["rows"][0]["flags"]
    assert board["rows"][0]["top_videos"][0]["bvid"] == "BVa2"

    store.publish_board(BoardResult("2026-07", "seasonal", "2026-07-15T00:00:00+08:00",
                                    SEASONAL_HALF_DAYS, ALGORITHM_VERSION, e2, base2, {}))
    with open_v2(anime_db, readonly=True) as con:
        assert [tuple(r) for r in con.execute("""
            SELECT period_type, is_current FROM ranking_run ORDER BY run_id
        """)] == [("weekly", 0), ("weekly", 1), ("seasonal", 1)]
        rows = con.execute("""
            SELECT e.anime_id, a.bgm_id, e.title, v.bvid
            FROM ranking_run r JOIN ranking_entry e USING(run_id)
            JOIN anime a USING(anime_id)
            JOIN ranking_top_video v ON v.run_id=e.run_id AND v.entity_type=e.entity_type
                AND v.entity_id=e.entity_id AND v.position=1
            WHERE r.period_type='seasonal' AND r.is_current=1 ORDER BY e.rank
        """)
        assert [tuple(r) for r in rows] == [
            (101, None, "原创番A", "BVa2"), (102, 555555, "热门番B", "BVb1")]

    store.append_ip_heat("ip:a", 12345, quality="measured")
    latest = store.get_latest_ip_heat("ip:a")
    assert latest is not None and latest["bili_heat"] == 12345

    # AliasProfile manual lock protection
    store.save_alias_profile(AliasProfile("ip:a", 101, "OriginalA", "原创番A", "manual", (), ("手写简称",), ("拉黑词",), None, "2026-07-01"))
    saved = store.save_resolved_profile(AliasProfile("ip:a", 101, "OriginalA", "原创番A", "moegirl", ("拉黑词", "自动简称"), (), (), None, "2026-07-02"))
    assert saved.manual_aliases == ("手写简称",)
    assert saved.blocked_aliases == ("拉黑词",)
    assert saved.auto_aliases == ("自动简称",)
    with open_v2(anime_db, readonly=True) as con:
        assert tuple(con.execute("""
            SELECT ip_id, bili_heat, quality FROM ip_metric_snapshot
        """).fetchone()) == ("ip:a", 12345, "measured")
        assert {tuple(r) for r in con.execute("""
            SELECT term, origin, verdict FROM alias WHERE entity_type='anime' AND entity_id='101'
        """)} == {("原创番A", "manual", "allow"), ("手写简称", "manual", "allow"),
                  ("拉黑词", "manual", "deny"), ("自动简称", "moegirl", "allow")}


def test_web_v2_weekly_and_live_heat_routes(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from backend.web.app import create_app
    from backend.web.shared import repo

    anime_db = tmp_path / "anime.db"
    init_v2_db(anime_db)
    with open_v2(anime_db) as con:
        con.execute("INSERT INTO ip(ip_id, name_cn, updated_at) VALUES ('ip:z', '测试新番Z', '2026-07-01')")
        con.execute(
            "INSERT INTO anime(anime_id, bgm_id, ip_id, name_cn, name_jp, season, start_date, type, updated_at) "
            "VALUES (201, 777777, 'ip:z', '测试新番Z', 'TestZ', '2026-07', '2026-07-01', 'TV', '2026-07-01')"
        )
    store = HeatStore(db_path=anime_db)
    targets = store.load_season_targets("2026-07")
    now = 1_783_500_000
    entries, base = score_season_pool(
        targets,
        {201: [_vid("BVz1", 9, 500_000, now, "测试新番Z神回")]},
        half_days=WEEKLY_HALF_DAYS, eval_ts=now,
    )
    store.publish_board(BoardResult("2026-07", "weekly", "2026-07-15T00:00:00+08:00", 7.0, ALGORITHM_VERSION, entries, base, {}))
    store.append_ip_heat("ip:z", 88888, quality="measured")

    monkeypatch.setattr(repo, "anime_db", anime_db)
    monkeypatch.setattr(repo, "index_db", anime_db)
    with TestClient(create_app(enable_background=False)) as client:
        wk = client.get("/api/heat/weekly?season=2026-07")
        assert wk.status_code == 200, wk.text
        data = wk.json()
        assert data["rows"][0]["animeId"] == 201
        assert data["rows"][0]["topVideos"][0]["bvid"] == "BVz1"

        runs = client.get("/api/heat/weekly/runs?season=2026-07")
        assert runs.status_code == 200
        assert len(runs.json()["runs"]) == 1

        live = client.get("/api/heat?bgm_id=777777")
        assert live.status_code == 200, live.text
        assert live.json()["heat"] == 88888
        assert live.json()["cached"] is True


def test_pool_window_ignores_last_season(tmp_path, monkeypatch):
    store = HeatStore(tmp_path / "pool.db")
    start = date(2026, 7, 1)
    lower = int(timeutil.day_start(start - timedelta(days=180)).timestamp())
    upper = int(timeutil.day_start(start).timestamp())
    previous = _vid("previous", 1, 100, upper - 86400)
    store.upsert_videos([previous, _vid("early", 1, 100, lower - 1), _vid("lower", 1, 100, lower),
                         _vid("upper", 1, 100, upper), _vid("future", 1, 100, upper + 1)], "2026-04")
    store.upsert_videos([previous], "2026-10")
    monkeypatch.setattr(timeutil, "ts", lambda: upper)
    assert {v.bvid for v in store.season_videos("2026-07")} == {"previous", "lower", "upper"}
    assert {v.bvid for v in store.season_videos("2026-07", upper - 1)} == {"previous", "lower"}


@pytest.mark.parametrize("period,half", [("weekly", WEEKLY_HALF_DAYS), ("seasonal", SEASONAL_HALF_DAYS)])
def test_engine_publishes_before_seasonal_feedback(tmp_path, monkeypatch, period, half):
    now = 1_783_500_000
    monkeypatch.setattr(timeutil, "ts", lambda: now)
    store = HeatStore(tmp_path / "engine.db")
    target = _target(1, "星海")
    monkeypatch.setattr(store, "load_season_targets", lambda _: [target])
    engine = HeatEngine(store=store)
    monkeypatch.setattr(engine, "_collect", AsyncMock(return_value=([], {}, {}, [])))
    score = Mock(return_value=([], []))
    sync = Mock()
    publish = Mock()
    monkeypatch.setattr(CharacterHeatEngine, "score_season", score)
    monkeypatch.setattr(CharacterHeatEngine, "sync_appearances_from_heat", sync)
    monkeypatch.setattr(store, "publish_board", publish)
    result = asyncio.run(engine.run_season("2026-07", period_type=period))
    score.assert_called_once_with("2026-07", half_days=half, eval_ts=now)
    publish.assert_called_once_with(result, males=[], females=[])
    if period == "seasonal":
        sync.assert_called_once_with([], [], min_ups=5, top_n=30)
    else:
        sync.assert_not_called()

    sync.reset_mock()
    publish.side_effect = RuntimeError("publish failed")
    with pytest.raises(RuntimeError, match="publish failed"):
        asyncio.run(engine.run_season("2026-07", period_type=period))
    sync.assert_not_called()
