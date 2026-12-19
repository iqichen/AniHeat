"""Heat V4 角色匹配边界。只用临时库与合成视频。"""
import pytest

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.heat.character import CharacterHeatEngine, VideoIndex
from backend.heat.models import VideoRecord
from backend.heat.store import HeatStore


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


def _roster(store):
    return CharacterHeatEngine(store.db_path).load_season("2026-07")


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
