"""Heat V4 角色匹配边界。只用临时库与合成视频。"""
import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.heat.character import CharacterHeatEngine, VideoIndex
from backend.heat.engine import HeatEngine
from backend.heat.models import SearchOutcome, SearchResult, VideoRecord
from backend.heat.scoring import compute_video_relevance, score_season_pool, work_weight
from backend.heat.store import HeatStore, _target


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "match.db"
    init_v2_db(path)
    with open_v2(path) as con:
        con.executescript("""
            INSERT INTO ip(ip_id,name_cn) VALUES ('a','海贼王'), ('b','星之旅');
            INSERT INTO anime(anime_id,ip_id,ip_order,name_cn,season,is_ongoing,type) VALUES
                (1,'a',1,'海贼王 艾尔巴夫篇','2026-04',1,'TV'),
                (2,'a',NULL,'海贼王 女英雄们的故事','2026-07',0,'TV'),
                (3,'b',1,'星之旅','2026-07',0,'TV');
            INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES
                (1,'a','路飞','M'), (2,'a','甚平','M'),
                (3,'b','千早爱音','F'), (4,'a','北极星','F');
            INSERT INTO appearance(anime_id,char_id) VALUES (1,1),(2,1),(1,2),(3,3),(1,4);
        """)
    db = HeatStore(path)
    db.save_alias("ip", "a", "航海王")
    return db


def _video(bvid, title, *tags):
    return VideoRecord(bvid, 1, "作者", title, tags, 1, 100, 1, 1, 1, 1, "1:00")


@pytest.mark.parametrize("short,other", [
    ("巴比伦", "绝对魔兽战线巴比伦尼亚"),
    ("伊甸", "战双帕弥什"),
    ("复仇者", "东京复仇者"),
    ("复仇者", "危机合约"),
    ("魂环", "斗罗大陆"),
])
def test_short_title_does_not_claim_another_series(store, short, other):
    base = store.load_season_targets("2026-04")[0]
    work = replace(base, title=short, ip_name=short, search_terms=(short,))
    assert compute_video_relevance(_video("a", short + " 预告"), work)
    assert not compute_video_relevance(_video("b", other, short), work)
    assert not compute_video_relevance(_video("c", short, other), work)
    original = replace(base, title=other, ip_name=other, search_terms=(other,))
    assert compute_video_relevance(_video("d", other, short), original)


def test_exception_is_not_an_ordinary_phrase(store):
    base = store.load_season_targets("2026-04")[0]
    work = replace(base, title="例外", ip_name="例外", search_terms=("例外",))
    assert not compute_video_relevance(_video("a", "超级英雄也不例外"), work)
    assert compute_video_relevance(_video("b", "网飞新番例外"), work)
    assert compute_video_relevance(_video("c", "《例外》科幻动画解说"), work)
    assert compute_video_relevance(_video("d", "十月新番", "例外"), work)


def _roster(store):
    return CharacterHeatEngine(store.db_path).load_season("2026-07")


def test_series_search_preserves_primary_manual_and_ip_before_translations():
    row = dict(ip_name="星之旅", ip_jp="", name_cn="星之旅 第四季 归来篇", name_jp="",
               type="TV", works=4, ip_order=4, anime_id=1, bgm_id=None, ip_id="a",
               start_date=None, season="2026-07", is_sensitive=False)
    aliases = [dict(term=term, origin=origin, verdict="allow", entity_type="anime")
               for term, origin in [("Star Trip Part IV", "anilist"), ("星之旅 归来", "bili"),
                                    ("星旅", "manual"), ("星之旅行", "v1_ref")]]
    assert _target(row, aliases).search_terms == ("星之旅 归来", "星旅", "星之旅", "星之旅行")
    assert "星之旅" not in _target(row, [*aliases, dict(term="星之旅", verdict="deny")]).search_terms


def test_weak_tag_is_downweighted_inside_author_group(store):
    t = store.load_ip_target(3, by="anime_id")
    a = _video("a", "星之旅回顾")
    b = _video("b", "混剪合集", "星之旅周边")
    assert work_weight(_video("d", "一个梗", "星之旅"), t) == 1
    assert work_weight(a, t) == work_weight(_video("c", "千早爱音的选择", "星之旅"), t) == 1
    assert work_weight(b, t) == pytest.approx(1 / 3)
    (entry,), _ = score_season_pool([t], {3: [a, b, b]}, half_days=90, eval_ts=1,
                                    baseline={"p0": 0})
    assert entry.score == pytest.approx(10000 * (1 + 1/9)**.5)
    assert (entry.video_count, entry.up_count) == (2, 1)
    assert entry.top_videos[1].contrib_pct == pytest.approx(.1)


def test_short_series_winner_also_fetches_specific_term():
    row = dict(ip_name="死神", ip_jp="", name_cn="死神 千年血战篇", name_jp="",
               type="TV", works=4, ip_order=4, anime_id=1, bgm_id=None, ip_id="a",
               start_date=None, season="2026-07", is_sensitive=False)
    t = _target(row, [])
    assert work_weight(_video("a", "河南小死神"), t) < 1
    assert work_weight(_video("b", "《死神》完结"), t) == 1
    assert work_weight(_video("c", "完结", "死神 千年血战篇"), t) == 1
    client = AsyncMock()

    async def search(term, **kwargs):
        v = dict(title=f"《{term}》", mid=1, duration="0:30", pubdate=1, bvid=term,
                 play=1000 if term == "死神" else 100)
        return SearchResult(SearchOutcome.VIDEOS, [v], 1)

    client.search_videos.side_effect = search
    asyncio.run(HeatEngine(client=client)._collect([t], {1: (0, 1)}, 90, 1, 1, False))
    assert {c.args[0] for c in client.search_videos.call_args_list if c.kwargs["order"] == "totalrank"} == set(t.search_terms)


def test_ongoing_mainline_clips_stay_in_character_pool_only(store):
    with open_v2(store.db_path) as db:
        db.execute("UPDATE ip SET name_jp='ONE PIECE FILM GOLD' WHERE ip_id='a'")
        db.execute("UPDATE anime SET name_jp='ONE PIECE HEROINES' WHERE anime_id=2")
    main, side = [store.load_ip_target(i, by="anime_id") for i in (1, 2)]
    assert "ONE PIECE HEROINES" in side.search_terms
    assert compute_video_relevance(_video("a", "航海王 路飞"), main)
    assert compute_video_relevance(_video("a", "海贼王 特别篇 HEROINES 简评"), side)
    assert compute_video_relevance(_video("b", "女主角动画", "ONE PIECE HEROINES"), side)
    assert not compute_video_relevance(_video("c", "其他女英雄们"), side)
    rows = [dict(bvid="main", title="航海王 路飞", play=999999, pubdate=1, duration="1:00"),
            dict(bvid="side", title="海贼王外传 女英雄们", play=100, pubdate=1, duration="1:00")]
    client = AsyncMock()
    client.search_videos.return_value = SearchResult(SearchOutcome.VIDEOS, rows)
    entries, baseline, _, videos, matched = asyncio.run(HeatEngine(store, client)._collect(
        [side], {2: (0, 1)}, 90, 1, 0, False))
    assert set(videos) == {"main", "side"} and set(matched[2]) == {"side"}
    assert entries[0].video_count == 1 and baseline["p0"] == 100
    assert score_season_pool([side], {2: list(videos.values())}, half_days=90, eval_ts=1) == (entries, baseline)


def test_guest_needs_show_context_in_both_languages(store):
    with open_v2(store.db_path) as db:
        db.execute("""INSERT INTO character(char_id,ip_id,name_cn,name_jp,gender)
                      VALUES (5,'b','初音未来','初音ミク','F')""")
        db.execute("INSERT INTO appearance(anime_id,char_id,bgm_relation) VALUES (3,5,'客串')")
    pool = [_video("jp", "初音ミク 演唱会"), _video("cn", "初音未来 演唱会"),
            _video("crossover", "星之旅 初音ミク 联动")]
    _, entries = _roster(store).score(pool, eval_ts=1, drop_zero=True)
    assert {e.char_id: [v.bvid for v in e.top_videos] for e in entries} == {5: ["crossover"]}


@pytest.mark.parametrize("title,tags,expected", [
    ("海贼王 路飞", (), [(1, 1)]),
    ("航海王 路飞", (), [(1, 1)]),
    ("甚平", ("航海王",), [(2, 1)]),
    ("航海王 艾尔巴夫篇 甚平", (), [(2, 1)]),
    ("航海王 外传 路飞", (), [(1, 2)]),
    ("海贼王 女英雄们的故事 路飞", ("航海王",), [(1, 2)]),
])
def test_shared_ip_alias_is_not_specific_to_a_side_story(store, title, tags, expected):
    males, _ = _roster(store).score([_video("v", title, *tags)], eval_ts=1, drop_zero=True)
    assert [(e.char_id, e.anime_id) for e in males] == expected


def test_alias_and_name_in_different_ips_require_context_except_bare_ok(store):
    store.save_alias("char", 3, "北 极 星")
    roster = _roster(store)
    pool = [_video("none", "北极星"), _video("b", "星之旅 北极星"),
            _video("a", "海贼王", "北极星"), _video("name", "千早爱音")]
    _, entries = roster.score(pool, eval_ts=1, include_shorts=False)
    assert {e.char_id: {v.bvid for v in e.top_videos} for e in entries} == {
        3: {"b", "name"}, 4: {"a"}}
    assert roster.queries[4] == "海贼王 北极星"
    store.save_alias("char", 3, "北极星", match_mode="bare_ok")
    _, entries = _roster(store).score(pool[:1], eval_ts=1, drop_zero=True)
    assert [e.char_id for e in entries] == [3]


def test_denied_alias_does_not_make_another_ip_name_ambiguous(store):
    store.save_alias("char", 3, "北极星")
    store.save_alias("char", 3, "北 极 星", verdict="deny")
    assert _roster(store).queries[4] == "北极星"


@pytest.mark.parametrize("allowed,denied", [
    (("ip", "b"), ("anime", 3)), (("anime", 3), ("ip", "b")), (("ip", "b"), ("ip", "b")),
])
def test_denied_context_alias_cannot_trigger_short_search_or_score(store, allowed, denied):
    store.save_alias(*allowed, "MyGO")
    store.save_alias(*denied, "Ｍｙ ＧＯ", verdict="deny")
    store.save_alias("ip", "b", "星旅")
    roster = _roster(store)
    denied_video = _video("blocked", "MyGO", "爱音")
    allowed_video = _video("allowed", "星旅", "爱音")
    assert not roster.short_plan(VideoIndex([denied_video]), [3], [])
    pool = VideoIndex([denied_video, allowed_video])
    assert roster.short_plan(pool, [3], []) == [("爱音", "click", 1)]
    _, entries = roster.score(pool, eval_ts=1, drop_zero=True)
    assert [(e.char_id, [v.bvid for v in e.top_videos]) for e in entries] == [(3, ["allowed"])]
