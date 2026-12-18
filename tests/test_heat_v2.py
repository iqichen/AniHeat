"""Unit and persistence tests for the clean-room V2 Bilibili heat engine (backend/heat)."""
from __future__ import annotations

import asyncio
import json
import math
from dataclasses import replace
from datetime import date, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.heat.engine import HeatEngine, _window
from backend.heat.models import AliasProfile, AnimeTarget, BoardResult, SearchOutcome, SearchResult, VideoRecord
from backend.heat.scoring import (
    ALGORITHM_VERSION,
    SEASONAL_HALF_DAYS,
    WEEKLY_HALF_DAYS,
    compute_video_relevance,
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
         duration: str = "3:00") -> VideoRecord:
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
    assert by_id[1].score == pytest.approx(1_000_000.0, rel=1e-3)
    # Same UP splitting 1x1M into 10x100k gives EXACTLY the same score!
    assert by_id[2].score == pytest.approx(by_id[1].score, rel=1e-3)
    # 10 distinct UPs with 100k each beat 1 UP with 1M by sqrt(10)
    assert by_id[3].score == pytest.approx(1_000_000.0 * math.sqrt(10), rel=1e-3)
    # Exact video contribution back-projection sums to 100%
    assert sum(tv.contribution for tv in by_id[1].top_videos) == pytest.approx(by_id[1].score, rel=1e-6)


def test_ip_heat_keeps_original_snapshot_units(monkeypatch):
    now = 1_783_500_000
    monkeypatch.setattr(timeutil, "ts", lambda: now)
    target = _target(1, "Test")
    store = Mock()
    store.load_ip_target.return_value = target
    store.ip_dates.return_value = [target.start_date]
    store.denied_terms.return_value = []
    client = AsyncMock()
    video = dict(bvid="pv", title="Test", play=120, pubdate=now, duration="1:00", mid=1)
    client.search_videos.return_value = SearchResult(SearchOutcome.VIDEOS, [video])

    result = asyncio.run(HeatEngine(store=store, client=client).compute_ip_heat(target.ip_id))
    assert result["heat"] == result["bili_heat"] == 11
    store.append_ip_heat.assert_called_once_with(target.ip_id, 11, quality="measured")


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

    assert by_id[1].score == pytest.approx(1_000_000 / (1 + (9 / 7) ** 2))
    spam = replace(v_9d, title="达尔文事变神回", tags=("咒术回战",))
    assert not compute_video_relevance(spam, t_a, {"达尔文事变"})
    assert compute_video_relevance(replace(spam, title="精彩剪辑"), t_a, {"达尔文事变"})


def test_duration_gate_full_credit_quality_and_projection():
    now = 1_780_000_000
    target = _target(1, "星之旅")
    videos = [_vid(str(i), 1, 10000, now, "盘点 星之旅", duration=d, like=1500)
              for i, d in enumerate(("0:14", "0:15", "2:00:00", "2:00:01", "unknown"))]
    assert compute_video_relevance(videos[1], target)
    baseline = {"p0": 0, "rates": {"like": .05}}
    entries, _ = score_season_pool([target], {1: videos}, half_days=7, eval_ts=now, baseline=baseline)
    entry, = entries
    expected = 100_000 * (math.sqrt(2) + 3) / 4 * math.sqrt(3)
    assert entry.score == pytest.approx(expected)
    assert {v.bvid for v in entry.top_videos} == {"1", "2", "4"}
    assert all(v.contribution == pytest.approx(expected / 3) for v in entry.top_videos)


def test_sensitive_excluded_from_baseline_and_percentiles():
    normal = [_target(1, "星之旅"), _target(2, "常青树", "ip:2")]
    hidden = replace(_target(3, "隐藏番"), is_sensitive=True)
    pool = {1: [_vid("a", 1, 100, 1)], 3: [_vid("b", 2, 1000000, 1)]}
    expected, base = score_season_pool(normal, pool, half_days=7, eval_ts=1)
    entries, actual = score_season_pool([hidden, *normal], pool, half_days=7, eval_ts=1)
    assert actual == base and entries[:-1] == expected
    last = entries[-1]
    assert last.rank == 3 and last.flags == ("SENSITIVE",)
    assert last.score == last.season_pct == last.video_count == 0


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

    monkeypatch.setattr(repo, "db_path", anime_db)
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


def test_premiere_window():
    start = date(2026, 7, 1)
    for first in (date(2026, 6, 1), date(2026, 8, 1)):
        target = replace(_target(1, "星海"), start_date=first.isoformat())
        lower = int(timeutil.day_start(min(first, start) - timedelta(days=30)).timestamp())
        assert _window(target, start, 1_783_500_000) == (lower, 1_783_500_000)


@pytest.mark.parametrize("period,extra", [("weekly", ("totalrank", 1)), ("seasonal", ("click", 2))])
def test_engine_memory_merge_and_publish(tmp_path, monkeypatch, period, extra):
    now = 1_783_500_000
    monkeypatch.setattr(timeutil, "ts", lambda: now)
    path = tmp_path / "engine.db"
    init_v2_db(path)
    with open_v2(path) as con:
        con.executescript("""
            INSERT INTO ip(ip_id,name_cn) VALUES('a','星之旅'),('b','隐藏番');
            INSERT INTO anime(anime_id,ip_id,ip_order,name_cn,season,is_sensitive)
            VALUES(1,'a',1,'星之旅','2026-07',0),(2,'b',1,'隐藏番','2026-07',1);
            INSERT INTO character(char_id,ip_id,name_cn,gender)
            VALUES(1,'a','蕾姆','F'),(2,'a','山田','M'),(3,'b','隐藏角色','M');
            INSERT INTO alias(entity_type,entity_id,term,term_norm,origin,verdict,match_mode)
            VALUES('char','1','蕾姆','蕾姆','manual','allow','bare_ok');
        """)
    lower = int(timeutil.day_start(date(2026, 6, 1)).timestamp())
    original = dict(bvid="pv", title="星之旅 蕾姆 山田", play=100, pubdate=lower, duration="0:15", mid=1)
    additions = [dict(original, bvid=str(i), title="蕾姆", mid=i, play=10000) for i in range(2, 6)]

    async def search(term, **kwargs):
        videos = [original]
        if term != "星之旅":
            videos += [*additions, dict(original, bvid="short", duration="0:14"),
                       dict(original, bvid="long", duration="2:00:01"),
                       dict(original, bvid="old", pubdate=lower - 1)]
        return SearchResult(SearchOutcome.VIDEOS, videos)

    client = AsyncMock()
    client.search_videos.side_effect = search
    engine = HeatEngine(db_path=path, client=client)
    result = asyncio.run(engine.run_season("2026-07", period_type=period, dump_cache=tmp_path))
    calls = client.search_videos.await_args_list
    assert all(c.kwargs["begin_s"] == lower and c.kwargs["end_s"] == now for c in calls)
    assert {c.args[0] for c in calls} == {"星之旅", "蕾姆", "星之旅 山田"}
    for term in ("蕾姆", "星之旅 山田"):
        assert {(c.kwargs["order"], c.kwargs["page"]) for c in calls if c.args[0] == term} == {
            ("click", 1), extra}
    assert result.baseline["p0"] == 100
    assert result.entries[0].season_pct == 1 and result.entries[0].video_count == 1
    data = json.loads((tmp_path / f"2026-07-{period}.json").read_text(encoding="utf8"))
    assert data["matched"] == {"1": ["pv"]} and len(data["videos"]) == 5
    with open_v2(path, readonly=True) as con:
        assert dict(con.execute("SELECT title,video_count FROM ranking_entry")) == {
            "星之旅": 1, "隐藏番": 0, "蕾姆": 5, "山田": 1}
        flags = con.execute("SELECT flags_json FROM ranking_entry WHERE title='隐藏番'").fetchone()[0]
        assert json.loads(flags) == ["SENSITIVE"]
        assert con.execute("SELECT count(*) FROM appearance").fetchone()[0] == int(period == "seasonal")
