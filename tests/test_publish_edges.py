"""发布与续跑边界。使用临时 V2 库，禁止访问真实搜索服务。"""
import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.heat import batch
from backend.heat.models import BoardResult, ScoredEntry
from backend.lib import db, timeutil


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "boards.db"
    monkeypatch.setattr(db, "ANIME_DB", path)
    init_v2_db(path)
    with open_v2(path) as con:
        con.executescript("""
            INSERT INTO ip(ip_id) VALUES('ip:a');
            INSERT INTO anime(anime_id, ip_id) VALUES(1,'ip:a');
            INSERT INTO character(char_id, name_cn, gender) VALUES(2,'甲','M'),(3,'乙','F');
        """)
    return batch._GuardedStore(10)


ANIME = ScoredEntry(1, None, "ip:a", "作品", 100, 1, 1.0, 6, 5)
MALE = replace(ANIME, title="甲", char_id=2)
FEMALE = replace(ANIME, title="乙", char_id=3)
WEEK = BoardResult("2026-10", "weekly", "2026-12-18T04:00:00+08:00", 7, batch.HEAT_ALGO,
                   [ANIME], {}, {"outcomes": {"videos": 6}, "merged_videos": 6})
SEASON = replace(WEEK, period_type="seasonal", half_days=90)


def test_representative_change_retains_series_delta_and_character_identity(store):
    with open_v2(store.db_path) as con:
        con.execute("INSERT INTO anime(anime_id, ip_id) VALUES(4, 'ip:a')")
    store.publish_board(WEEK, males=[MALE], females=[FEMALE])
    switched = replace(ANIME, anime_id=4, title="电影", score=125)
    run = store.publish_board(replace(WEEK, entries=[switched]), males=[MALE], females=[FEMALE])
    with open_v2(store.db_path, readonly=True) as con:
        rows = con.execute("""
            SELECT entity_type,entity_id,rank_delta,score_change_pct,flags_json
            FROM ranking_entry WHERE run_id=? ORDER BY entity_type
        """, (run,)).fetchall()
    assert [tuple(r[:4]) for r in rows] == [
        ("anime", "4", 0, 25.0), ("char_f", "3", 0, 0.0), ("char_m", "2", 0, 0.0)]
    assert all("NEW" not in r["flags_json"] for r in rows)


@pytest.mark.parametrize("kind", ["anime", "char_m", "char_f"])
def test_weekly_resume_requires_all_three_groups_in_current_run(store, kind):
    store.publish_board(WEEK, males=[MALE], females=[FEMALE])
    run = store.publish_board(WEEK, males=[MALE], females=[FEMALE])
    since = timeutil.now() - timedelta(minutes=30)
    assert batch._completed(store.db_path, "weekly", since, 10) == {WEEK.season}
    with open_v2(store.db_path) as con:
        con.execute("DELETE FROM ranking_entry WHERE run_id=? AND entity_type=?", (run, kind))
    # 历史跑次仍有三榜，不得跨 run 拼接为“合格”。
    assert not batch._completed(store.db_path, "weekly", since, 10)


@pytest.mark.parametrize("board", [SEASON, WEEK])
def test_draft_is_not_a_completed_board(store, board):
    run = store.publish_board(board, males=[MALE], females=[FEMALE])
    with open_v2(store.db_path) as con:
        con.execute("UPDATE ranking_run SET status='draft' WHERE run_id=?", (run,))
    assert not batch._completed(store.db_path, board.period_type, None, 10)


def test_guard_rejects_weekly_when_all_entries_in_a_group_would_be_filtered(store):
    old = store.publish_board(WEEK, males=[MALE], females=[FEMALE])
    with pytest.raises(batch.SearchUnavailable):
        store.publish_board(WEEK, males=[replace(MALE, score=0)], females=[FEMALE])
    with open_v2(store.db_path, readonly=True) as con:
        assert dict(con.execute("SELECT run_id, is_current FROM ranking_run")) == {old: 1}


@pytest.mark.parametrize("force", [False, True])
def test_weekly_rechecks_after_another_job_publishes_during_search(store, monkeypatch, force):
    competing_run = []

    class Engine:
        def __init__(self, store, concurrency):
            self.store = store

        async def run_season(self, season, *, period_type):
            # 初次检查为空。模拟另一进程在本次联网搜索期间发布了同季周榜。
            competing_run.append(store.publish_board(WEEK, males=[MALE], females=[FEMALE]))
            self.store.publish_board(WEEK, males=[MALE], females=[FEMALE])
            return WEEK

        async def close(self):
            pass

    monkeypatch.setattr(batch, "HeatEngine", Engine)
    since = timeutil.now() - timedelta(minutes=30)
    result = asyncio.run(batch.run_batch(
        seasons=[WEEK.season], period="weekly", since=since, force=force, retries=0))
    assert result["failed"] == []
    assert result["skipped" if not force else "success"] == [WEEK.season]
    with open_v2(store.db_path, readonly=True) as con:
        runs = dict(con.execute("SELECT run_id, is_current FROM ranking_run"))
        assert len(runs) == 1 + int(force)
        assert runs[competing_run[0]] == int(not force)


def test_appearance_sync_requires_current_seasonal_and_separate_evidence(store):
    evidence = ([MALE], [replace(FEMALE, up_count=4)])
    store.publish_board(WEEK, males=[MALE], females=[FEMALE], appearance_boards=evidence)
    store.publish_board(SEASON, males=[MALE], females=[FEMALE])
    store.publish_board(replace(SEASON, as_of="2026-12-17"), males=[MALE], females=[FEMALE],
                        appearance_boards=evidence)
    with open_v2(store.db_path, readonly=True) as con:
        assert not con.execute("SELECT 1 FROM appearance").fetchone()
    store.publish_board(SEASON, males=[MALE], females=[FEMALE], appearance_boards=evidence)
    with open_v2(store.db_path, readonly=True) as con:
        assert dict(con.execute("SELECT char_id, bgm_relation FROM appearance")) == {2: "bili_inferred"}


@pytest.mark.parametrize("bad_stats", [None, {"outcomes": None}, {"outcomes": {"packet": "1"}}])
def test_invalid_stats_do_not_abort_remaining_seasons(store, monkeypatch, bad_stats):
    engine = AsyncMock()
    good_stats = dict(SEASON.stats, character_outcomes={"packet": 2}, short_outcomes={"packet": 3})
    engine.run_season.side_effect = [replace(SEASON, stats=bad_stats),
                                     replace(SEASON, season="2026-07", stats=good_stats)]
    monkeypatch.setattr(batch, "HeatEngine", lambda **kwargs: engine)
    result = asyncio.run(batch.run_batch(seasons=["2026-10", "2026-07"], retries=0))
    assert result["failed"] == ["2026-10"]
    assert result["success"] == ["2026-07"]
    assert result["packets"] == 5
    engine.close.assert_awaited_once()
