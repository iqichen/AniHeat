"""离线反例。角色归属、简称补搜和贡献必须基于同一份有效投稿。"""
from dataclasses import replace

import pytest

from backend.heat.character import CharacterRoster, VideoIndex
from backend.heat.models import AnimeTarget, VideoRecord
from backend.heat.scoring import normalize


def _work(aid, ip, title):
    return AnimeTarget(aid, aid, ip, ip, title, "", "TV", None, "2026-01", False, (title,))


def _video(title, *tags, bvid="A", **kwargs):
    return replace(VideoRecord(bvid, 1, "UP", title, tags, 100, 100, 1, 1, 1, 1, "1:00"), **kwargs)


@pytest.fixture
def cast():
    targets = {1: _work(1, "星之旅", "星之旅 正篇"), 2: _work(2, "星之旅", "星之旅 外传"),
               3: _work(3, "常青树", "常青树")}
    names = {1: "一条瑛", 2: "一条瑛二", 3: "初始T细胞", 4: "调节性T细胞", 5: "T细胞",
             6: "炼狱杏寿郎", 7: "炼狱千寿郎", 8: "异界寿郎", 9: "菜月昴", 10: "C.C.",
             11613: "尼古喵喵"}
    people = {cid: dict(name_cn=name, gender="M", anime_id=3 if cid == 8 else 1, bgm_char_id=cid)
              for cid, name in names.items()}
    terms = {(r["anime_id"], cid): {normalize(r["name_cn"]): True} for cid, r in people.items()}
    terms[1, 5]["t细胞"] = False
    terms[1, 9]["486"] = True
    terms[2, 9] = terms[1, 9]
    official = {cid: {targets[r["anime_id"]].ip_id} for cid, r in people.items()}
    shorts = {3: {"t细胞"}, 4: {"t细胞"}, 6: {"寿郎", "杏寿郎"}, 7: {"寿郎"}, 8: {"寿郎"}}
    return CharacterRoster(targets, people, terms, {2}, {}, official, shorts)


def _entries(cast, pool, **kwargs):
    return {e.char_id: e for board in cast.score(pool, eval_ts=100, drop_zero=True, **kwargs)
            for e in board}


@pytest.mark.parametrize("main,alt,name,other", [
    (7588, 7592, "江户川柯南", "工藤新一"),
    (7604, 9646, "赤井秀一", "冲矢昴"),
])
def test_ranking_merges_valid_videos_before_shared_credit(cast, main, alt, name, other):
    for cid, title in [(main, name), (alt, other)]:
        cast.people[cid] = dict(name_cn=title, gender="M", anime_id=1, bgm_char_id=cid)
        cast.terms[1, cid] = {title: True}
        cast.official[cid] = {"星之旅"}
        cast.queries[cid] = title
    cast.shorts[alt] = {other[-2:]}
    pool = [_video(name + other + " 一条瑛", other[-2:], "星之旅"),
            _video(other, bvid="B", mid=2),
            _video("星之旅", other[-2:], bvid="C", mid=3),
            _video("常青树 " + other, bvid="D")]
    rough = cast.score(pool, eval_ts=100, merge_identities=False, drop_zero=True)
    assert {e.char_id for e in rough[0]} == {main, alt, 1}
    assert {name, other} <= {q[0] for q in cast.search_plan(rough, False)}
    final = _entries(cast, pool)
    assert final.keys() == {main, 1}
    assert final[main].title == name and final[main].up_count == 3
    assert {v.bvid for v in final[main].top_videos} == {"A", "B", "C"}
    # 同一批稿只挂在一个角色编号上，主角和同稿其他人的贡献都应一致。
    cast.terms[1, main].update(cast.terms.pop((1, alt)))
    cast.shorts[main] = cast.shorts.pop(alt)
    del cast.people[alt]
    assert _entries(replace(cast), pool) == final


def test_alternate_only_season_keeps_valid_candidate(cast):
    cast.people[7592] = dict(name_cn="工藤新一", gender="M", anime_id=1, bgm_char_id=3455)
    cast.terms[1, 7592] = {"工藤新一": True}
    assert _entries(cast, [_video("工藤新一")]).keys() == {7592}


@pytest.mark.parametrize("video,ids", [
    (_video("一条瑛二"), {2}),
    (_video("一条瑛二和一条瑛"), {1, 2}),
    (_video("一条瑛二", "一条瑛"), {1, 2}),
    (_video("星之旅 调节性T细胞"), {4}),
    (_video("星之旅", "T细胞"), {5}),
    (_video("星之旅 初始T细胞", "T细胞"), {3, 5}),
    (_video("星之旅", "寿郎"), set()),
    (_video("星之旅", "寿郎", "杏寿郎"), {6}),
    (_video("常青树", "寿郎"), {8}),
])
def test_distinct_mentions_required_for_nested_names_and_ambiguous_suffixes(cast, video, ids):
    assert _entries(cast, [video]).keys() == ids


def test_shared_pool_obeys_each_premiere_for_names_and_shorts(cast):
    cast.queries = {6: "炼狱杏寿郎", 8: "异界寿郎", 9: "菜月昴"}
    starts = cast.set_windows({1: (100, 100), 2: (110, 100)}, 80, 100)
    assert starts["寿郎"] == 80 and starts["杏寿郎"] == 100 and starts["菜月昴"] == 100
    before = _video("星之旅 炼狱杏寿郎", "杏寿郎", pubdate=99)
    assert not cast.short_plan(VideoIndex([before]), [6], [], eval_ts=100)
    assert not _entries(cast, [before])
    assert _entries(cast, [replace(before, pubdate=100)])[6].video_count == 1
    assert _entries(cast, [_video("常青树 异界寿郎", pubdate=80)])[8].video_count == 1
    assert not _entries(cast, [_video("星之旅 外传 菜月昴")])


def test_ambiguous_suffixes_do_not_trigger_additional_search(cast):
    index = VideoIndex([_video("星之旅", "寿郎", "Ｔ细胞", "杏寿郎")])
    assert cast.short_plan(index, [3, 4, 6, 7, 8], []) == [("杏寿郎", "click", 1)]


@pytest.mark.parametrize("video,ids", [
    (_video("i486DX2 跑分"), set()),
    (_video("第1486章"), set()),
    (_video("我说啊，４８６到底是谁啊"), {9}),
    (_video("re0 486 MAD"), {9}),
    (_video("CCleaner"), set()),
    (_video("【C.C.】剪辑"), {10}),
    (_video("i486DX2", "486"), {9}),
])
def test_ascii_names_need_boundaries_in_the_original_title(cast, video, ids):
    assert _entries(cast, [video]).keys() == ids


def test_unrelated_context_blocks_bare_names_even_without_its_own_character_hit(cast):
    assert not _entries(cast, [_video("常青树 一条瑛二")])
    assert not _entries(cast, [_video("一条瑛二", "常青树")])
    assert not _entries(cast, [_video("星之旅 外传 一条瑛二")])
    assert _entries(cast, [_video("星之旅 一条瑛二", "常青树")]).keys() == {2}
    assert _entries(cast, [_video("一条瑛二 异界寿郎")]).keys() == {2, 8}


@pytest.mark.parametrize("bad", [dict(play=0), dict(pubdate=101), dict(duration="0:10"), dict(mid=-1)])
def test_ineligible_videos_cannot_move_characters_across_shows_or_change_shared_credit(cast, bad):
    main = _video("星之旅 正篇 菜月昴 一条瑛")
    extra = [_video("星之旅 外传 菜月昴", bvid=key, **bad) for key in ("B", "C")]
    expected = _entries(cast, [main])
    assert expected[9].anime_id == 1
    assert _entries(cast, [main, *extra]) == expected
    assert _entries(cast, VideoIndex([main, *extra])) == expected
    assert not _entries(cast, extra)


def test_same_bv_versions_have_one_vote_and_one_set_of_tags(cast):
    earlier = _video("星之旅 外传 菜月昴", "杏寿郎")
    chosen = _video("星之旅 正篇 菜月昴", "T细胞", play=200)
    future = replace(earlier, pubdate=101, play=500)
    expected = _entries(cast, [chosen])
    assert expected.keys() == {5, 9}
    assert _entries(cast, [earlier, earlier, chosen, future]) == expected
    assert _entries(cast, [future, chosen, earlier, earlier]) == expected
    pool = [earlier, earlier]
    index = VideoIndex(pool)
    assert index.videos == [earlier]
    pool.append(chosen)
    index.update(pool)
    assert index.videos == [chosen]
    assert not index.tagged.get("杏寿郎")
    assert index.tagged["t细胞"] == {0}
    assert not cast.short_plan(index, [6], [])
    pool.append(future)
    index.update(pool)
    assert _entries(cast, index) == expected
    assert not cast.short_plan(index, [6], [], eval_ts=100)
    limited = VideoIndex(pool, eval_ts=100)
    assert not cast.short_plan(limited, [6], [])
    assert limited.through(200) is limited


def test_replacement_in_full_pool_updates_existing_index(cast):
    pool = {"A": _video("一条瑛二")}
    index = VideoIndex(pool.values())
    pool["A"] = _video("星之旅", "杏寿郎")
    pool["B"] = _video("常青树", "寿郎", bvid="B")
    index.update(pool.values())
    assert _entries(cast, index) == _entries(cast, list(pool.values()))
    assert _entries(cast, index).keys() == {6, 8}


def test_shared_ip_does_not_outvote_a_full_version_title(cast):
    cast.targets[4] = _work(4, "星之旅", "星之旅 第二季")
    cast.terms[4, 9] = cast.terms[1, 9]
    generic = _video("星之旅 菜月昴")
    main = _video("星之旅 正篇 菜月昴", bvid="B")
    second = _video("星之旅 第二季 菜月昴", bvid="C")
    assert _entries(cast, [generic])[9].anime_id == 1
    entry = _entries(cast, [generic, second])[9]
    assert (entry.anime_id, entry.video_count) == (4, 2)
    assert _entries(cast, [main, second])[9].anime_id == 1
    assert _entries(cast, [_video("星之旅 正篇 vs 星之旅 第二季 菜月昴")])[9].anime_id == 1
    assert _entries(cast, [_video("星之旅 菜月昴", "星之旅 第二季")])[9].anime_id == 4


def test_derived_characters_and_long_tail_keep_their_original_rules(cast):
    assert not _entries(cast, [])
    values = _entries(cast, [], anime_scores={1: 1000})
    assert values.keys() == {11613}
    assert (values[11613].score, values[11613].video_count, values[11613].top_videos) == (600, 0, ())
    video = _video("一条瑛二")
    entries = cast.score([video, video], eval_ts=100 + 14 * 86400, half_days=7, drop_zero=True)[0]
    assert [(e.char_id, e.video_count, e.score) for e in entries] == [(2, 1, 2000)]
