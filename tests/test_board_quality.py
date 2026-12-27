"""首页候选与结构校验。所有网络响应均为本地构造。"""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.heat.batch import _healthy, _packet_count
from backend.heat.board_quality import board_quality, stage_queries
from backend.heat.engine import HeatEngine
from backend.heat.models import AnimeTarget, ScoredEntry, SearchOutcome, SearchResult, TopVideoEvidence
from backend.lib import timeutil

NOW = 1770000000


def role(i):
    video = TopVideoEvidence(f"BV{i}", "合集", "UP", 1, 100, NOW, 100., 1.)
    return ScoredEntry(9, None, "series", f"角色{i}", 100., i, 1., 1, 1,
                       top_videos=(video,), char_id=i)


def test_review_single_author_without_penalty_or_cutoff():
    rows = [role(i) for i in range(1, 14)]
    result = board_quality(rows, kind="male", eval_ts=NOW)
    assert result["rows"] == 13 and len(result["review"]) == 10
    assert result["gaps"] == {"3": 0, "10": 0}
    assert result["review"][0]["notes"] == ["single_up", "majority_video"]
    assert [r.score for r in rows] == [100.] * 13
    derived = replace(role(1), char_id=11613, video_count=0, up_count=0, top_videos=())
    assert board_quality([derived], kind="female", eval_ts=NOW)["review"][0]["notes"] == ["derived"]
    with pytest.raises(ValueError):
        board_quality([replace(derived, char_id=2)], kind="female", eval_ts=NOW)


@pytest.mark.parametrize("change", [
    {"char_id": 1}, {"rank": 2}, {"score": float("nan")}, {"score": 101}, {"up_count": 2},
    {"top_videos": ()}, {"top_videos": (replace(role(11).top_videos[0], pubdate=NOW+1),)},
    {"top_videos": (replace(role(11).top_videos[0], contrib_pct=.25),)},
    {"video_count": 2, "top_videos": role(11).top_videos * 2},
])
def test_structural_errors_below_cutoff_are_rejected(change):
    rows = [role(i) for i in range(1, 12)]
    rows[-1] = replace(rows[-1], **change)
    with pytest.raises(ValueError, match="#11"):
        board_quality(rows, kind="male", eval_ts=NOW)


def test_explicit_guest_survives_but_the_same_actor_cannot_leak_into_other_installments():
    roster = SimpleNamespace(terms={(9, 1): {}}, targets={9: SimpleNamespace(ip_id="series")},
                             people={1: {"ip_id": "other", "gender": "M"}})
    assert board_quality([role(1)], kind="male", roster=roster, eval_ts=NOW)
    for r in (replace(role(1), anime_id=8), replace(role(1), ip_id="other")):
        with pytest.raises(ValueError, match="归属"):
            board_quality([r], kind="male", roster=roster, eval_ts=NOW)
    with pytest.raises(ValueError, match="归属"):
        board_quality([role(1)], kind="female", roster=roster, eval_ts=NOW)


def test_stage_probe_skips_covered_and_derived_and_deduplicates_across_boards():
    a = [role(i) for i in range(1, 12)]
    b = [replace(role(1), char_id=19), replace(role(2), char_id=11613, video_count=0)]
    queries = {1: "查过", 2: "同名", 10: "第十", 11: "第十一", 19: "同名", 11613: "折算"}
    assert stage_queries((a, b), queries, {("查过", "click", 1)}) == [
        ("同名", "click", 1), ("第十", "click", 1)]


def test_stage_probe_includes_only_missing_identity_queries():
    queries = {7588: "江户川柯南", 7592: "工藤新一", 7604: "赤井秀一", 9646: "冲矢昴"}
    boards = ([replace(role(1), char_id=7588), replace(role(2), char_id=7604)], [])
    done = {("工藤新一", "click", 1), ("赤井秀一", "click", 1)}
    assert stage_queries(boards, queries, done) == [
        ("江户川柯南", "click", 1), ("冲矢昴", "click", 1)]


def work(i=9, name="星之旅"):
    return AnimeTarget(i, None, str(i), name, name, "", "TV", None, "2026-01", False, (name,))


def test_winning_work_and_derived_credits_need_consistent_owners():
    a = replace(role(1), char_id=None, ip_id="9")
    with pytest.raises(ValueError, match="作品名录"):
        board_quality([a], kind="anime", work_ips={9: "other"}, eval_ts=NOW)
    with pytest.raises(ValueError, match="多个正分版本"):
        board_quality([a, replace(a, rank=2, anime_id=10)], kind="anime", eval_ts=NOW)
    d = replace(role(1), char_id=11613, video_count=0, up_count=0, top_videos=(), score=60.)
    assert board_quality([d], kind="female", anime_scores={9: 100.}, eval_ts=NOW)
    with pytest.raises(ValueError, match="折算"):
        board_quality([d], kind="female", anime_scores={9: 10.}, eval_ts=NOW)


def test_work_request_failures_keep_outcomes_separate_from_valid_empty_results():
    client = AsyncMock()

    async def query(term, **kwargs):
        outcome = {"星之旅": SearchOutcome.EMPTY, "找不到": SearchOutcome.BANNED,
                   "网络错误": SearchOutcome.ERROR}[term]
        return SearchResult(outcome, [])

    client.search_videos.side_effect = query
    works = [work(), work(10, "找不到"), work(11, "网络错误")]
    engine = HeatEngine(client=client)
    _, _, stats, _, _ = asyncio.run(engine._collect(
        works, {w.anime_id: (1, NOW) for w in works}, 7, NOW, 0, False))
    assert stats["missing_first_pages"] == 2
    assert stats["missing_work_outcomes"] == {"10": {"banned": 1}, "11": {"error": 1}}
    health = stats["search_health"]
    assert health["failures"] == {"banned": 1, "error": 1}
    assert {e["anime_id"] for e in health["examples"]} == {10, 11}


@pytest.fixture
def season_db(tmp_path, monkeypatch):
    monkeypatch.setattr(timeutil, "ts", lambda: NOW)
    path = tmp_path / "boards.db"
    init_v2_db(path)
    with open_v2(path) as con:
        con.executescript("""
            INSERT INTO ip(ip_id,name_cn) VALUES('a','星之旅');
            INSERT INTO anime(anime_id,ip_id,ip_order,bgm_id,name_cn,season)
              VALUES(9,'a',1,101,'星之旅','2026-01');
        """)
        for i in range(1, 17):
            con.execute("INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES(?,'a',?,'M')",
                        (i, f"人物{i:02}"))
            con.execute("""INSERT INTO char_screen(season,anime_id,char_id,screen_score,screened_at)
                    VALUES('2026-01',9,?,?,'2026-01-01')""", (i, i))
    return path


def clip(i, plays):
    return dict(bvid=f"BV{i}", title=f"星之旅 人物{i:02}", mid=i, play=plays, duration="1:00", pubdate=NOW)


def test_one_extra_pass_keeps_discovery_slots_baseline_and_never_follows_newcomers(season_db):
    client = AsyncMock()

    async def query(term, **kwargs):
        if term == "星之旅":
            return SearchResult(SearchOutcome.VIDEOS, [clip(i, 100) for i in range(1, 11)])
        if term == "人物07":
            return SearchResult(SearchOutcome.VIDEOS, [clip(7, 100), clip(11, 10**6)], retry_reason="timeout")
        if term == "人物08":
            return SearchResult(SearchOutcome.PACKET, [])
        if term == "人物09":
            return SearchResult(SearchOutcome.BANNED, [])
        return SearchResult(SearchOutcome.EMPTY, [])

    client.search_videos.side_effect = query
    result = asyncio.run(HeatEngine(db_path=season_db, client=client).run_season(
        "2026-01", period_type="weekly", publish=False))
    primary = [c.args[0] for c in client.search_videos.await_args_list if c.kwargs["order"] == "click"
               and c.kwargs["page"] == 1]
    assert all(primary.count(f"人物{i:02}") == 1 for i in [*range(1, 11), 13, 14, 15, 16])
    assert "人物11" not in primary
    assert result.stats["stage_queries"] == 4
    health = result.stats["search_health"]
    assert health["pages"] == client.search_videos.await_count
    assert health["retries"] == {"timeout": 1} and health["recovered"] == 1
    assert {(e["stage"], e["term"], e["page"]) for e in health["examples"]} == {
        ("top10", "人物08", 1), ("top10", "人物09", 1)}
    assert result.stats["stage_outcomes"] == {"videos": 1, "packet": 1, "banned": 1, "empty": 1}
    coverage = result.stats["stage_coverage"]
    assert (coverage["7"], coverage["8"], coverage["9"], coverage["11"]) == (
        "videos", "packet", "banned", "not_searched")
    assert _packet_count(result.stats) == 1 and not _healthy(result.stats, 0)
    assert result.baseline["p0"] == 100 and result.entries[0].video_count == 10
    assert result.stats["board_quality"]["male"]["rows"] == 11
