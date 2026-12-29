"""Offline tests of the search / attribution / aggregation boundary."""
import asyncio
from dataclasses import replace
from datetime import date
import json
from unittest.mock import AsyncMock, Mock

import pytest

from backend.heat.engine import HeatEngine, _begin, _record
from backend.heat.models import AnimeTarget, SearchOutcome, SearchResult
from backend.heat.scoring import compute_video_relevance, derive_search_terms, normalize, score_season_pool
from backend.lib import timeutil
from scripts.maintenance.season_analysis import _pools


def target(title, ip, aid=1, *, movie=True):
    terms = derive_search_terms(title, ip, (), (), movie, movie_primary=title)
    return AnimeTarget(aid, None, str(aid), ip, title, "", "Movie" if movie else "TV", "2026-07-01",
                       "2026-07", movie, (*terms, ip) if movie else (title,))


def raw(title, play=100, **kwargs):
    return dict(dict(title=title, bvid="BV1", mid=1, duration="0:25", pubdate=100, play=play), **kwargs)


@pytest.mark.parametrize("fields", [
    {"play": 2**63}, {"mid": -1}, {"like": True}, {"favorites": 1.9},
    {"play": "9" * 5000}, {"bvid": "   "}, {"review": float("inf")},
])
def test_search_snapshot_cannot_win_by_clamping_or_truncation(fields):
    assert _record(raw("本作", **fields)) is None
    good = _record(raw("本作", play="100", like=None, likes="8"))
    assert good.play == 100 and good.like == 8 and good.reply == 0


@pytest.mark.parametrize("film,ip,fragment,other", [
    ("电影的阿松", "阿松", "的", "不看JOJO的人猜替身名字"),
    ("电影 光之美少女 All Stars F", "光之美少女 All Stars", "f", "轰20大战F35"),
    ("橘色奇迹 -未来-", "橘色奇迹", "未来", "初音未来EX-AID"),
    ("数码宝贝大冒险 tri. 第三章告白", "数码宝贝大冒险tri.", "告白", "七夕告白墙"),
    ("剧场总集篇 SSSS.古立特", "SSSS.古立特", "剧场", "原神剧场"),
    ("剧场版 物怪 唐伞", "物怪", "唐伞", "东方MMD 绯色的唐伞"),
    ("剧场版 物怪 火鼠", "物怪", "火鼠", "忧郁的物怪庵"),
    ("亚人 -冲突-", "亚人", "冲突", "超级赛亚人"),
    ("剧场版 黄金拼图 谢谢你!!", "黄金拼图", "谢谢你", "谢谢你 辛美尔"),
    ("FLCL Progressive", "FLCL", "progressive", "刀剑神域 Progressive"),
])
def test_movie_fragment_needs_context_even_in_legacy_cache(film, ip, fragment, other):
    t = target(film, ip)
    assert fragment not in {normalize(s) for s in t.search_terms}
    legacy = replace(t, search_terms=(fragment, *t.search_terms))
    wrong = _record(raw(other, 10**7, bvid="BV2"))
    right = _record(raw(film))
    assert compute_video_relevance(right, t) and not compute_video_relevance(wrong, legacy)
    (entry,), baseline = score_season_pool([legacy], {1: [wrong, right]}, half_days=7, eval_ts=100)
    assert entry.video_count == 1 and baseline["p0"] == 100
    assert entry.top_videos[0].bvid == "BV1" and entry.top_videos[0].contrib_pct == pytest.approx(1)


@pytest.mark.parametrize("film,ip,text,tags", [
    ("剧场版 物怪 唐伞", "物怪", "怪化猫《唐伞》", ""),
    ("剧场版 物怪 火鼠", "物怪", "第二章 火鼠", "怪化猫"),
    ("电影 光之美少女 All Stars F", "光之美少女 All Stars", "全明星F预告", "光之美少女"),
    ("电影 光之美少女 All Stars F", "光之美少女 All Stars", "F剧场版全明星战斗", "光之美少女"),
    ("数码宝贝大冒险 tri. 第二章决意", "数码宝贝大冒险tri.", "数码宝贝tri.第2章视觉图公开", ""),
    ("剧场总集篇 SSSS.古立特", "SSSS.古立特", "剧场总集篇", "SSSS.GRIDMAN"),
    ("游戏人生 零", "游戏人生", "动画剧场版", "游戏人生,零"),
])
def test_title_and_tags_can_establish_the_film_together(film, ip, text, tags):
    t = target(film, ip)
    v = _record(raw(text, tag=tags))
    assert compute_video_relevance(v, t)
    (entry,), _ = score_season_pool([t], {1: [v]}, half_days=90, eval_ts=100)
    assert entry.score > 0


def test_middle_ip_and_short_sibling_do_not_erase_complete_title():
    film = "ANEMONE/交响诗篇 Hi-Evolution"
    t = replace(target(film, "交响诗篇"), sibling_movie_subtitles=("hievolution", "f"))
    assert t.search_terms[0] == film
    assert compute_video_relevance(_record(raw(film)), t)
    assert not compute_video_relevance(_record(raw("交响诗篇 Hi-Evolution")), t)
    other = replace(target("阿松 闪耀的果实", "阿松"), sibling_movie_subtitles=("的",))
    assert compute_video_relevance(_record(raw("阿松的故事")), other)


@pytest.mark.parametrize("film,ip,sibling", [
    ("阿松 闪耀的果实", "阿松", "电影的阿松"),
    ("电影 光之美少女 Dream Stars", "光之美少女 All Stars", "电影 光之美少女 All Stars F"),
    ("总集篇 星海 前篇", "星海", "总集篇 星海 后篇"),
])
def test_explicit_sibling_does_not_exclude_a_roundup(film, ip, sibling):
    t = replace(target(film, ip), sibling_movie_titles=(normalize(sibling),))
    other = _record(raw(sibling))
    assert not compute_video_relevance(other, t)
    assert compute_video_relevance(replace(other, title=sibling + " 与 " + film), t)
    (empty,), _ = score_season_pool([t], {1: [other]}, half_days=7, eval_ts=100)
    assert not empty.video_count


def test_fragment_inside_another_title_cannot_establish_a_movie():
    t = target("游戏人生 零", "游戏人生")
    crossover = _record(raw("盘点", tag="游戏人生,从零开始的异世界生活"))
    assert compute_video_relevance(crossover, t)  # generic IP mention only
    (entry,), _ = score_season_pool([t], {1: [crossover]}, half_days=7, eval_ts=100)
    assert entry.video_count == 1 and not entry.score
    assert compute_video_relevance(_record(raw("剧场版阿松主题曲")), target("电影的阿松", "阿松"))


@pytest.mark.parametrize("film,ip,caption,tags,exact", [
    ("数码宝贝大冒险 tri. 第二章决意", "数码宝贝大冒险tri.",
     "数码宝贝大冒险tri P1 主题曲", "剧场版", "数码宝贝大冒险tri 第2章"),
    ("游戏人生 零", "游戏人生", "《另一部》宣布推出剧场版", "游戏人生", "游戏人生剧场版"),
    ("剧场版 链锯人 蕾塞篇", "链锯人", "如果链锯人换个导演", "动画电影", "蕾塞篇预告"),
    ("龙珠超 布罗利", "龙珠超", "如果布罗利遇见布欧", "龙珠超", "龙珠超 布罗利 PV"),
    ("剧场总集篇 SSSS.古立特", "SSSS.古立特", "剧场总集篇 SSSS.DYNAZENON",
     "SSSS.GRIDMAN", "SSSS.GRIDMAN 总集篇预告"),
])
def test_series_mentions_keep_discounted_credit_but_do_not_establish_film(film, ip, caption, tags, exact):
    t = target(film, ip)
    other = _record(raw(caption, tag=tags))
    dedicated = _record(raw(exact, bvid="BV2", mid=2))
    opts = dict(half_days=7, eval_ts=100)
    (alone,), _ = score_season_pool([t], {1: [other]}, **opts)
    assert alone.video_count == 1 and alone.score == 0
    (pair,), _ = score_season_pool([t], {1: [other, dedicated]}, **opts)
    assert [v.bvid for v in pair.top_videos] == ["BV2", "BV1"]
    assert 0 < pair.top_videos[1].contrib_pct < .5


@pytest.mark.parametrize("film,ip,caption,tags,exact", [
    ("剧场版 咒术回战 0", "咒术回战", "咒术回战男神人气排行", "", "乙骨忧太｜咒术回战0"),
    ("剧场版 咒术回战 0", "咒术回战", "咒术回战01集", "", "剧场版 咒术回战0/1080P"),
    ("剧场版 咒术回战 0", "咒术回战", "咒术回战0.5秒", "", "咒回零"),
    ("电影 五等分的新娘", "五等分的花嫁", "五等分的新娘第二季", "", "五等分的新娘剧场版"),
    ("电影 五等分的新娘", "五等分的花嫁", "打工魔王漫画版", "五等分的花嫁,剧场版", "五等分剧场版的主题OP"),
    ("电影 五等分的新娘", "五等分的花嫁", "五等分的花嫁声优传", "", "电影《五等分新娘》的pv2"),
    ("哆啦A梦：大雄的绘画奇遇记", "哆啦A梦", "1997 发条都市", "哆啦A梦剧场版", "绘画奇遇记"),
    ("哆啦A梦：大雄的绘画奇遇记", "哆啦A梦", "历年剧场版剪辑", "哆啦A梦剧场版", "大雄的绘世界物语"),
    ("哆啦A梦：大雄的绘画奇遇记", "哆啦A梦", "大雄的恐龙", "哆啦A梦剧场版", "大雄的繪畫奇遇記"),
    ("哆啦A梦：大雄的绘画奇遇记", "哆啦A梦", "大雄的恐龙", "哆啦A梦剧场版", "哆啦A梦新剧场版何以成为近年最佳"),
])
def test_film_edition_keeps_generic_hits_at_reduced_weight(film, ip, caption, tags, exact):
    t = target(film, ip)
    assert "0" not in t.search_terms
    other = _record(raw(caption, tag=tags))
    dedicated = _record(raw(exact, tag=ip, bvid="BV2", mid=2))
    assert compute_video_relevance(other, t) and compute_video_relevance(dedicated, t)
    opts = dict(half_days=7, eval_ts=100)
    (alone,), _ = score_season_pool([t], {1: [other]}, **opts)
    assert alone.score == 0
    (pair,), _ = score_season_pool([t], {1: [other, dedicated]}, **opts)
    assert [v.bvid for v in pair.top_videos] == ["BV2", "BV1"]
    assert 0 < pair.top_videos[1].contrib_pct < .5


@pytest.mark.parametrize("marker,other,correct", [("第4幕", "第一幕", "第四幕"), ("第四部", "第5部", "第4部")])
def test_numbered_films_reject_sibling_only_in_live_and_cached_pools(marker, other, correct):
    film = target(f"星海 {marker}", "星海")
    film = replace(film, sibling_movie_titles=(normalize("星海 " + other),))
    for title, tag, expected in [
        ("星海预告 " + other, "", False),
        ("星海预告", other, False),
        ("星海 " + other + " 与 " + correct, "", True),
        ("星海预告", correct, True),
        ("星海 第一部分", "", True),
        ("星海 第一部队", "", True),
        ("星海 第一章", "", True),
    ]:
        clip = _record(raw(title, tag=tag))
        assert compute_video_relevance(clip, film) is expected
        (entry,), _ = score_season_pool([film], {film.anime_id: [clip]}, half_days=7, eval_ts=100)
        assert (entry.score > 0) is expected


@pytest.mark.parametrize("title,ip,wrong,real", [
    ("名侦探柯南VS怪盗基德", "名侦探柯南", "名侦探柯南剧场版 M26", "名侦探柯南VS怪盗基德 总集篇"),
    ("蜡笔小新：梦境世界大突击", "蜡笔小新", "蜡笔小新电影版恐怖镜头", "梦之世界大突击"),
])
def test_series_movie_marker_alone_does_not_identify_the_edition(title, ip, wrong, real):
    film = target(title, ip)
    film = replace(film, search_terms=(*film.search_terms, real))
    for caption, positive in [(wrong, False), (real, True)]:
        clip = _record(raw(caption, tag=ip + "剧场版"))
        (row,), _ = score_season_pool([film], {1: [clip]}, half_days=7, eval_ts=100)
        assert (row.score > 0) is positive


def test_kid_compilation_requires_conan_as_the_other_party():
    film = target("名侦探柯南VS怪盗基德", "名侦探柯南")
    for title, ok in [("安室透VS怪盗基德", False), ("鲁邦三世 VS 怪盗基德", False),
                      ("M27先导集：柯南VS基德", True), ("名侦探柯南VS怪盗基德 总集篇", True)]:
        clip = _record(raw(title, tag="名侦探柯南剧场版"))
        assert compute_video_relevance(clip, film)
        (row,), _ = score_season_pool([film], {1: [clip]}, half_days=7, eval_ts=100)
        assert (row.score > 0) is ok


def test_crown_handler_chapters_with_no_chinese_ordinal():
    film = replace(target("Princess Principal Crown Handler 第2章", "Princess Principal"),
                   sibling_movie_titles=("princessprincipalcrownhandler第1章",))
    for label, expected in [("2章先行预览", True), ("Chapter 1", False), ("全3章", False)]:
        clip = _record(raw("Princess Principal Crown Handler " + label))
        (entry,), _ = score_season_pool([film], {1: [clip]}, half_days=7, eval_ts=100)
        assert (entry.score > 0) is expected


def test_movie_sibling_edition_in_localized_captions():
    film = replace(target("银河英雄传说 Die Neue These 激突 第2章", "银河英雄传说"),
                   sibling_movie_subtitles=("dieneuethese策谋",))
    for label in ("Die Neue These 第4季 策謀", "第4期 策谋"):
        assert not compute_video_relevance(_record(raw("银河英雄传说 " + label + " 第2章")), film)
    assert compute_video_relevance(_record(raw("银河英雄传说 Die Neue These 激突 第二章")), film)
    geass = replace(target("Code Geass 反叛的鲁路修 II 叛道", "Code Geass 反叛的鲁路修"),
                    sibling_movie_subtitles=("i兴道", "iii皇道"))
    assert not compute_video_relevance(_record(raw("Code Geass 反叛的鲁路修 兴道 开头片段")), geass)
    assert compute_video_relevance(_record(raw("Code Geass 反叛的鲁路修 兴道与叛道")), geass)


def test_numbered_chapters_need_the_right_number_when_subtitle_is_shared():
    t = replace(target("星海 序曲 第2章", "星海"), sibling_movie_titles=("星海序曲第1章",))
    other = _record(raw("星海 序曲 第一章"))
    assert not compute_video_relevance(other, t)
    for name, expected in [("星海 序曲", False), ("星海 序曲 第二章", True),
                           ("星海 序曲 第1章 与 星海 序曲 第2章", True)]:
        (entry,), _ = score_season_pool([t], {1: [_record(raw(name))]}, half_days=7, eval_ts=100)
        assert (entry.score > 0) is expected


@pytest.mark.parametrize("caption,tags,expected", [
    ("星海纪元剧场版首映现场", "", True),
    ("归途城观后感", "星海纪元", True),
    ("故人归来预售开启", "星海纪元", True),
    ("星海纪元归途城漫画结局", "电影", False),
    ("归途城观后感", "其他系列", False),
    ("星海纪元 第二章首映", "", False),
    ("另一部电影的首映", "星海纪元,归途城", False),
])
def test_only_unambiguous_chapter_one_accepts_cinema_captions(caption, tags, expected):
    film = target("剧场版 星海纪元 归途城篇 第一章 故人归来", "星海纪元")
    video = _record(raw(caption, tag=tags))
    opts = dict(half_days=90, eval_ts=100)
    (entry,), _ = score_season_pool([film], {1: [video]}, **opts)
    assert (entry.score > 0) is expected
    sequel = replace(film, sibling_movie_titles=("星海纪元归途城篇第二章",))
    (entry,), _ = score_season_pool([sequel], {1: [video]}, **opts)
    assert entry.score == 0


def test_conflicting_tags_do_not_turn_a_series_clip_into_a_film_announcement():
    t = replace(target("剧场版 物怪 火鼠", "物怪"), sibling_movie_subtitles=("唐伞",))
    for title, expected in [("怪化猫活动", False), ("怪化猫 火鼠", True), ("火鼠与唐伞", True)]:
        v = _record(raw(title, tag="怪化猫,火鼠,唐伞,剧场版"))
        (entry,), _ = score_season_pool([t], {1: [v]}, half_days=7, eval_ts=100)
        assert (entry.score > 0) is expected


def test_unanchored_film_cannot_dilute_other_work_or_baseline():
    film = target("银魂 剧场版 吉原大炎上", "银魂")
    work = target("另一番", "另一番", 2, movie=False)
    shared = _record(raw("另一番 与 银魂"))
    broad = _record(raw("银魂", 100000, bvid="BV2", mid=2, like=500))
    options = dict(half_days=7, eval_ts=100)
    (reference,), baseline = score_season_pool([work], {2: [shared]}, **options)
    (actual, empty), compare = score_season_pool([work, film], {1: [shared, broad], 2: [shared]}, **options)
    assert compare == baseline and actual.score == reference.score
    assert empty.score == 0 and empty.video_count == 2 and not empty.top_videos


@pytest.mark.parametrize("reverse", [False, True])
def test_concurrent_pages_use_the_work_specific_snapshot(reverse):
    targets = [target("甲作品", "甲作品", movie=False), target("乙作品", "乙作品", 2, movie=False)]
    client = AsyncMock()

    async def query(term, **kwargs):
        if (term == "甲作品") == reverse:
            await asyncio.sleep(.005)
        items = ([raw(term, 1), raw(term, 100)] if term == "甲作品"
                 else [raw(term, 99999, pubdate=49), raw(term, 400, pubdate=60)])
        return SearchResult(SearchOutcome.VIDEOS, list(reversed(items)) if reverse else items)

    client.search_videos.side_effect = query
    entries, baseline, _, global_pool, by_work = asyncio.run(HeatEngine(store=Mock(), client=client)._collect(
        targets, {1: (70, 100), 2: (50, 100)}, 7, 100, 0, True))
    assert baseline["p0"] == 400 and global_pool["BV1"].play == 400
    assert by_work[1]["BV1"].play == 100
    assert [(r.anime_id, r.video_count, r.top_videos[0].play, r.top_videos[0].title) for r in entries] == [
        (2, 1, 400, "乙作品"), (1, 1, 100, "甲作品")]


def test_cache_keeps_anime_snapshot_separate_from_supplement_and_role_window(tmp_path, monkeypatch):
    start = date(2026, 7, 1)
    begin = _begin(start)
    now = int(timeutil.day_start(date(2026, 7, 10)).timestamp())
    monkeypatch.setattr(timeutil, "ts", lambda: now)
    series = replace(target("本作", "本作", movie=False), start_date="2026-03-20")
    store, client = Mock(), AsyncMock()
    store.load_season_targets.return_value = [series]
    roster = Mock(queries=["角色名"])
    roster.set_windows.return_value = {"角色名": begin}
    roster.score.return_value = ([], [])
    roster.search_plan.return_value = [("角色名", "click", 1)]
    roster.short_plan.return_value = []
    characters = Mock()
    characters.load_season.return_value = roster
    monkeypatch.setattr("backend.heat.engine.CharacterHeatEngine", lambda _: characters)

    async def query(term, **kwargs):
        items = ([raw("本作", 100, pubdate=now), raw("本作先导", 50, bvid="BV2", pubdate=begin-1)]
                 if term == "本作" else [raw("角色名", 1000, pubdate=now)])
        return SearchResult(SearchOutcome.VIDEOS, items)

    client.search_videos.side_effect = query
    result = asyncio.run(HeatEngine(store=store, client=client).run_season("2026-07", publish=False,
                                                                        dump_cache=tmp_path))
    characters.load_season.assert_called_once_with("2026-07", known_at=timeutil.from_ts(now))
    store.publish_board.assert_not_called()
    cache = json.loads((tmp_path / "2026-07-seasonal.json").read_text(encoding="utf8"))
    pool, matched = _pools(cache)
    assert cache["window_basis"] == "premiere"
    assert cache["period_type"] == "seasonal" and cache["exported_at"]
    assert cache["scoring_revision"] == result.stats["scoring_revision"]
    assert cache["algorithm_version"] == result.algorithm_version
    assert cache["character_begin"] == _begin(date(2026, 3, 20))
    assert [v.play for v in roster.score.call_args.args[0].videos] == [1000, 50]
    assert [v.play for v in pool] == [1000, 50] and [v.play for v in matched[1]] == [100, 50]
    replay, baseline = score_season_pool([series], matched, eval_ts=now, half_days=90)
    assert result.entries == replay and result.baseline == baseline
    cache.pop("matched_overrides")
    cache.pop("character_begin")
    pool, matched = _pools(cache)
    assert len(pool) == 2 and matched[1][0].play == 1000
