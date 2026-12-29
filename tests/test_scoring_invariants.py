"""离线复现重复召回、异步乱序、极值与证据分配。"""
from dataclasses import replace
from itertools import permutations
from math import fsum, inf, isfinite, nan, sqrt

import pytest

from backend.heat.models import AnimeTarget, VideoRecord
from backend.heat.scoring import (
    RawScore, SharedTopFive, compute_dynamic_baseline, prefer_video,
    raw_contributions, score_season_pool, score_videos, unique_videos, valid_video,
)

NOW = 1_790_000_000
DAY = 86_400
A = VideoRecord("A", 1, "UP", "投稿", (), NOW, 100, 0, 0, 0, 0, "0:30")
B = replace(A, bvid="B", mid=2, play=400, like=4)


def _target(i, *, sensitive=False):
    return AnimeTarget(i, i, str(i), str(i), str(i), "", "TV", None, "2026-07", False,
                       (str(i),), is_sensitive=sensitive)


def _season(targets, pools):
    return score_season_pool(targets, pools, eval_ts=NOW, half_days=7)


def test_series_combines_unique_clips_before_uploader_and_cross_ip_budgets():
    first = _target(1)
    sequel = replace(_target(2), ip_id=first.ip_id)
    other = _target(3)
    same_up = replace(A, bvid="C", play=900)
    pools = {1: [A, B], 2: [B, same_up], 3: [B]}
    evidence = {}
    rows, baseline = score_season_pool([first, other, sequel], pools, eval_ts=NOW, half_days=7,
                                       evidence_by_ip=evidence)
    assert {v.bvid for v in evidence[first.ip_id]} == {"A", "B", "C"}
    assert evidence[other.ip_id] == [B]
    reference = _season([sequel, other], {2: [A, B, same_up], 3: [B]})
    assert (rows, baseline) == reference == _season([sequel, other, first], pools)
    winner = rows[0]
    assert (winner.anime_id, winner.video_count, winner.up_count) == (2, 3, 2)
    assert {v.bvid for v in winner.top_videos} == {"A", "B", "C"}
    assert fsum(v.contrib_pct for v in winner.top_videos) == pytest.approx(1)


def test_duplicate_editions_keep_one_whole_snapshot_and_a_stable_representative():
    first = _target(1)
    second = replace(_target(2), ip_id=first.ip_id)
    assert _season([second, first], {1: [A], 2: [A]}) == _season([first], {1: [A]})
    high = replace(A, play=900, title="较完整的投稿")
    pools = {1: [A, B], 2: [high]}
    rows, base = _season([first, second], pools)
    assert (rows, base) == _season([second, first], pools)
    assert rows[0].video_count == 2
    assert rows[0].top_videos[0].title == high.title
    assert base == compute_dynamic_baseline([high, B])


def test_unanchored_film_cannot_lend_unrelated_heat_to_tv_sibling():
    tv = _target(1)
    film = replace(_target(2), ip_id=tv.ip_id, ip_name="航海", title="航海 剧场版 星之船",
                   is_franchise_movie=True)
    broad = replace(B, title="航海", play=10**9)
    assert _season([tv, film], {1: [A], 2: [broad]}) == _season([tv], {1: [A]})
    exact = replace(B, title="星之船")
    rows, base = _season([tv, film], {1: [A], 2: [A, exact]})
    assert (rows, base) == _season([replace(film, is_franchise_movie=False)], {2: [A, exact]})


def test_duplicate_not_extra_l2_mass_or_extra_vote_for_baseline():
    assert score_videos([A, A], {"p0": 0}, half_days=7, eval_ts=NOW)[:3] == (10_000, 1, 1)
    base = compute_dynamic_baseline([A, A, B, A])
    assert base == compute_dynamic_baseline([A, B])
    assert base["p0"] == 175 and base["rates"]["like"] == .005
    assert _season([_target(1)], {1: [A, A, B, A]}) == _season([_target(1)], {1: [A, B]})


def test_conflicting_snapshots_keep_one_whole_row_and_never_use_future_metrics():
    high = replace(A, play=900, author="另一快照", title="更新", tags=("标签",))
    missing = replace(A, mid=0, play=40_000)
    future = replace(A, pubdate=NOW + 1, play=100_000)
    old = replace(A, like=200)
    expected = _season([_target(1)], {1: [high, B]})
    for variant in permutations((old, high, missing, future)):
        assert unique_videos(variant, eval_ts=NOW) == {"A": high}
        assert compute_dynamic_baseline(variant, eval_ts=NOW) == compute_dynamic_baseline([high])
        assert _season([_target(1)], {1: [*variant, B]}) == expected
    earlier = replace(high, pubdate=NOW - 1)
    assert prefer_video(high, earlier) is prefer_video(earlier, high) is earlier
    with pytest.raises(ValueError):
        prefer_video(A, B)


def test_cross_work_baseline_is_global_but_evidence_cannot_cross_match_pools():
    left = replace(A, title="作品一", play=100, pubdate=NOW - DAY)
    right = replace(A, title="作品二", play=900, pubdate=NOW - 2 * DAY)
    targets = [_target(1), _target(2), _target(4, sensitive=True), _target(3, sensitive=True)]
    pools = {1: [left, left], 2: [right, B], 3: [replace(A, play=10**10)]}
    entries, baseline = _season(targets, pools)
    assert (entries, baseline) == _season(targets[::-1], pools)
    assert baseline == compute_dynamic_baseline([right, B])
    for row in entries[:2]:
        own = left if row.anime_id == 1 else right
        clip = next(v for v in row.top_videos if v.bvid == "A")
        assert (clip.title, clip.play, clip.pubdate) == (own.title, own.play, own.pubdate)
    assert [e.anime_id for e in entries[2:]] == [3, 4]


@pytest.mark.parametrize("changes", [
    dict(bvid=" "), dict(bvid=" A"), dict(mid=-5), dict(mid=True), dict(pubdate=0),
    dict(pubdate=NOW+1), dict(duration="0:14"), dict(play=0), dict(play=10**500),
    dict(like=-10), dict(favorites=nan), dict(danmaku=inf), dict(reply=2**63),
])
def test_bad_sample_does_not_replace_good_snapshot_or_poison_another_entry(changes):
    invalid = replace(A, **changes)
    assert not valid_video(invalid, eval_ts=NOW)
    assert _season([_target(1)], {1: [invalid, A, B]}) == _season([_target(1)], {1: [A, B]})
    assert compute_dynamic_baseline([invalid, B], eval_ts=NOW) == compute_dynamic_baseline([B])


@pytest.mark.parametrize("base", [
    {}, {"p0": 0, "rates": None}, {"p0": nan}, {"p0": 10**500}, {"p0": 0, "like": -1},
    {"p0": 0, "like": inf}, {"p0": 0, "like": 1e-315}, {"p0": 0, "like": 5e-304},
])
def test_impossible_baselines_fail_explicitly(base):
    videos = [replace(A, bvid=str(i), like=1) for i in range(3)]
    with pytest.raises(ValueError):
        raw_contributions(videos, base, half_days=7, eval_ts=NOW)


def test_timestamp_and_weight_must_be_usable_even_if_the_pool_is_empty():
    with pytest.raises(ValueError):
        compute_dynamic_baseline([], eval_ts=nan)
    with pytest.raises(ValueError):
        score_season_pool([], {}, half_days=inf, eval_ts=NOW)
    with pytest.raises(ValueError):
        raw_contributions([A], {"p0": 0}, half_days=5e-324, eval_ts=NOW + DAY)


def test_largest_sql_counts_keep_finite_baseline_and_projection():
    n = 2**63 - 1
    v = replace(A, play=n, like=n, mid=n)
    total, _, _, clips = score_videos([v], compute_dynamic_baseline([v]), half_days=7, eval_ts=NOW)
    assert isfinite(total) and total == pytest.approx(sqrt(n) * 1000)
    assert clips[0].contrib_pct == 1


@pytest.mark.parametrize("half", [7, 90])
def test_same_uploader_l2_with_long_tail_and_projected_shares(half):
    second = replace(A, bvid="B", pubdate=NOW - half * DAY)
    third = replace(A, bvid="C", pubdate=NOW - 2 * half * DAY, mid=0)
    total, count, ups, clips = score_videos(
        [A, second, second, third], {"p0": 0}, half_days=half, eval_ts=NOW)
    group = sqrt(10_000**2 + 5_000**2)
    assert (count, ups) == (3, 2)
    assert total == pytest.approx(group + 2_000)
    assert {v.bvid: v.contribution for v in clips} == pytest.approx(
        {"A": 10_000**2 / group, "B": 5_000**2 / group, "C": 2_000})
    assert fsum(v.contrib_pct for v in clips) == pytest.approx(1)


def test_shared_top_five_is_stable_and_truncation_keeps_full_denominator():
    videos = [replace(A, bvid=str(i), mid=1 + i % 3, play=2**i) for i in range(49)]
    pool = videos + videos[:8] + videos[-8:]
    raw = raw_contributions(pool, {"p0": 0}, half_days=7, eval_ts=NOW)
    assert raw == raw_contributions(pool[::-1], {"p0": 0}, half_days=7, eval_ts=NOW)
    bad = RawScore(inf, 1, 1, [raw.items[0]])
    budget = SharedTopFive([(1, raw), (2, raw), (3, bad)])
    assert budget.finalize(bad, 3) == (0, ())
    score, all_clips = budget.finalize(raw, len(pool))
    assert len(all_clips) == raw.video_count == 49
    factor = 2**.4 / 2
    assert score == pytest.approx(fsum(v * (factor if i < 5 else 1) for i, (_, v) in enumerate(raw.items)))
    assert fsum(v.contribution for v in all_clips) == pytest.approx(score)
    assert fsum(v.contrib_pct for v in all_clips) == pytest.approx(1)
    assert budget.finalize(raw, 3) == (score, all_clips[:3])
    assert fsum(v.contrib_pct for v in all_clips[:3]) < 1
