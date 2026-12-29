"""角色引擎仅使用临时 V2 和离线 API 响应。"""
import asyncio
import json
import math
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.heat.char_screen import CharacterScreener
from backend.heat.character import CharacterHeatEngine, VideoIndex, _suffixes
from backend.heat.engine import HeatEngine
from backend.heat.models import SearchOutcome, SearchResult, VideoRecord
from backend.heat.scoring import derive_search_terms
from backend.heat.store import HeatStore

SEASON = "2026-01"
NOW = 1770000000


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "v2.db"
    init_v2_db(path)
    with open_v2(path) as con:
        con.executescript("""
            INSERT INTO ip(ip_id,name_cn) VALUES('a','星之旅'),('b','常青树');
            INSERT INTO anime(anime_id,ip_id,ip_order,bgm_id,name_cn,season,is_ongoing) VALUES
              (1,'a',1,101,'星之旅 第一季','2025-01',0),
              (2,'a',2,102,'星之旅 第二季','2026-01',0),
              (3,'a',NULL,103,'星之旅 外传','2026-01',0),
              (4,'b',1,104,'常青树','1990-01',1);
            INSERT INTO ranking_run(season,period_type,period_key,as_of,half_days,algorithm_version,created_at)
              VALUES('2026-01','seasonal','2026-01','2026-02-02',90,'test','2026-02-02');
            INSERT INTO ranking_entry(run_id,entity_id,anime_id,ip_id,title,rank,score,season_pct)
              VALUES(1,'2',2,'a','星之旅 第二季',1,100,1),
                    (1,'3',3,'a','星之旅 外传',2,20,0);
        """)
    return path


def _video(key, title, tags=(), mid=1):
    return VideoRecord(key, mid, "作者", title, tags, NOW, 10000, 500, 200, 50, 20, "2:00")


def _member(cid, relation="配角", cv=True):
    return {"id": cid, "relation": relation, "actors": [{"id": 1}] if cv else []}


def _engine(path, subjects, details, tags=None):
    bgm, tag = path.parent / "bgm.json", path.parent / "tag.json"
    bgm.write_text(json.dumps({"subjects": {101: [], 102: [], 103: [], 104: [], **subjects},
                               "characters": details}), encoding="utf8")
    tag.write_text(json.dumps(tags or {}), encoding="utf8")
    return CharacterScreener(path, bgm_cache=bgm, tag_cache=tag)


def test_continuous_screen_reference_and_snapshot(database):
    with open_v2(database) as con:
        con.executescript("""
            INSERT INTO character(char_id,ip_id,bgm_char_id,name_cn,name_jp,gender) VALUES
              (1,'a',501,'爱丽丝·莉亚','Alice','F'),
              (2,NULL,502,'前代勇者','Old Hero','M'),
              (3,NULL,998,'无关人物','Nobody','M');
        """)
    HeatStore(database).save_alias("char", 1, "小莉", origin="v1_ref")
    subjects = {101: [_member(502, "主角")],
                102: [_member(501), _member(503, "客串"), _member(504, "背景"),
                      _member(505, cv=False), _member(506)]}
    details = {
        501: {"name": "Alice", "gender": "male", "stat": {"collects": 3000, "comments": 50},
              "infobox": [{"key": "别名", "value": [{"v": "星 之 旅"}, {"v": "小爱"}]}]},
        502: {"name": "Old-Hero", "stat": {"collects": 300}},
        503: {"name": "客串甲", "stat": {"collects": 1000}},
        504: {"name": "背景乙", "stat": {"collects": 999, "comments": 10000}},
        506: {"name": "无性角色", "gender": "other"},
    }
    engine = _engine(database, subjects, details, {"爱丽丝·莉亚": 99, "莉亚": 999999})
    rows = engine.screen(SEASON, top_k=2)
    assert [c.bgm_char_id for c in rows] == [501, 503, 502, 506]
    assert [c.decision for c in rows] == ["keep", "keep", "drop", "drop"]
    assert [c.active_w for c in rows] == [1, .90, .85, 1]
    assert [c.gender for c in rows] == ["F", "U", "M", "X"]
    assert rows[2].name_cn == "前代勇者"
    expected = 3115**.30 * (3125 / (3100 + 1000 + 300 + 4 * 25))**.30 * math.sqrt(math.log(100) + 2)
    assert rows[0].screen_score == pytest.approx(expected)
    with open_v2(database, readonly=True) as con:
        assert not con.execute("SELECT 1 FROM char_screen").fetchone()
        assert con.execute("SELECT count(*) FROM character").fetchone()[0] == 3

    engine.screen(SEASON, top_k=2, apply=True)
    with open_v2(database, readonly=True) as con:
        cid = con.execute("SELECT char_id FROM character WHERE bgm_char_id=501").fetchone()[0]
    HeatStore(database).save_alias("char", cid, "星之旅", verdict="deny")
    engine.screen(SEASON, top_k=2, apply=True)
    with open_v2(database, readonly=True) as con:
        assert con.execute("SELECT count(*) FROM character").fetchone()[0] == 4
        assert con.execute("SELECT origin FROM alias WHERE term='小莉'").fetchone()[0] == "v1_ref"
        assert con.execute("SELECT count(*) FROM char_screen").fetchone()[0] == 2
        row = con.execute("""
            SELECT * FROM char_screen JOIN character USING(char_id) WHERE bgm_char_id=501
        """).fetchone()
        assert row["char_id"] != 501 and row["decision"] == "keep"
        assert row["screen_score"] == pytest.approx(expected)
        assert row["bili_tag_use"] == 99 and row["gender"] == "F"
        assert {"小莉", "小爱"} <= set(r[0] for r in con.execute(
            "SELECT term FROM alias WHERE entity_type='char' AND verdict='allow'"))
        assert [r[0] for r in con.execute("""
            SELECT anime_id FROM appearance JOIN character USING(char_id) WHERE bgm_char_id=502
        """)] == []
    males, females = CharacterHeatEngine(database).score_season(SEASON, [], eval_ts=NOW)
    assert not males and [e.char_id for e in females] == [cid]
    engine.screen(SEASON, top_k=3, apply=True)
    with open_v2(database, readonly=True) as con:
        assert [r[0] for r in con.execute("""
            SELECT anime_id FROM appearance JOIN character USING(char_id) WHERE bgm_char_id=502
        """)] == [1]


def test_filtered_current_member_can_return_from_previous_cast(database):
    engine = _engine(database, {102: [_member(501, "客串")], 101: [_member(501, "主角")]},
                     {501: {"name": "前代勇者"}})
    assert [(c.bgm_char_id, c.source_id) for c in engine.screen(SEASON)] == [(501, 1)]


def test_failed_prefetch_preserves_snapshot_and_retries_next_screen(database):
    engine = _engine(database, {102: [_member(501)]}, {501: {"name": "前代勇者"}})
    engine.screen(SEASON, apply=True)
    engine.offline = False
    del engine.cache["subjects"]["103"]
    engine.cache["subjects"]["102"] = [_member(502)]
    engine.cache["characters"]["502"] = {"name": "新勇者"}
    with patch("httpx.Client") as client:
        get = client.return_value.get
        get.side_effect = [TimeoutError(), TimeoutError(), Mock(status_code=200, json=lambda: [])]
        with pytest.raises(RuntimeError, match="subjects/103"):
            engine.screen(SEASON, apply=True)
        assert "103" not in engine.cache["subjects"]
        with open_v2(database, readonly=True) as con:
            assert [r[0] for r in con.execute(
                "SELECT bgm_char_id FROM char_screen JOIN character USING(char_id)")] == [501]
        assert [c.bgm_char_id for c in engine.screen(SEASON, apply=True)] == [502]
        assert engine.cache["subjects"]["103"] == []


def test_missing_heat_defaults_to_zero_and_no_cast_cap(database):
    ids = range(1, 43)
    engine = _engine(database, {104: [_member(i) for i in ids]},
                     {i: {"name": f"演员{i}", "stat": {"collects": i}} for i in ids})
    assert engine.screen(SEASON, top_k=1) == []
    with open_v2(database) as con:
        con.execute("""
            INSERT INTO ranking_entry(run_id,entity_id,anime_id,ip_id,title,rank,score,season_pct)
            VALUES(1,'4',4,'b','常青树',3,10,0)
        """)
    rows = engine.screen(SEASON, top_k=1)
    assert len(rows) == 42 and rows[0].bgm_char_id == 42
    assert rows[0].screen_score > 0 and rows[0].anime_id == 4


@pytest.fixture
def roster(database):
    with open_v2(database) as con:
        con.executescript("""
            INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES
              (11,'a','男主角','M'),(12,'a','女主角','F'),(13,'a','D','M'),
              (14,'a','小雪','F'),(15,'a','无性角色','X');
            INSERT INTO appearance(anime_id,char_id) VALUES(1,11),(3,12),(2,13),(2,14),(2,15);
        """)
    return database


def test_ongoing_dates_and_first_appearance(database):
    with open_v2(database) as con:
        con.executescript("""
            INSERT INTO anime(anime_id,ip_id,ip_order,season,start_date,is_ongoing) VALUES
              (5,'a',3,'2026-04','2026-03-01',1),(6,'a',NULL,NULL,'2026-03-31',1),
              (7,'a',NULL,NULL,'2026-04-01',1),(8,'a',NULL,NULL,NULL,1);
            INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES
              (21,'a','未来角色','M'),(22,'a','老角色','M'),(23,'a','回归角色','M'),(24,'a','未来外传角色','F');
            INSERT INTO appearance(anime_id,char_id) VALUES(5,21),(5,23),(1,23),(7,24);
        """)
    roster = CharacterHeatEngine(database).load_season(SEASON)
    assert set(roster.targets) == {2, 3, 4, 6}
    assert roster.side == {3, 6}
    assert set(roster.people) == {22, 23}


@pytest.mark.parametrize("cid,name,gender,coeff", [
    (11613, "尼古喵喵", "F", 0.60),
    (21, "范马刃牙", "M", 0.50),
])
def test_self_titled_scores_and_search(database, cid, name, gender, coeff):
    engine = CharacterHeatEngine(database)
    pool = [_video("shared", f"星之旅 第二季 {name} 同伴角色")]
    with open_v2(database) as con:
        con.execute("INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES(50,'a','同伴角色',?)",
                    (gender,))
    index = 0 if gender == "M" else 1
    solo = engine.score_season(SEASON, pool, eval_ts=NOW)[index][0]
    assert solo.score > 0
    with open_v2(database) as con:
        con.execute("INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES(?,'a',?,?)",
                    (cid, name, gender))
    cast = engine.load_season(SEASON)
    regular = cast.score(pool, eval_ts=NOW)
    assert cast.score(pool, eval_ts=NOW, anime_scores={3: 100}) == regular
    assert (name, "click", 1) in cast.search_plan(regular, False)
    assert next(e for e in regular[index] if e.char_id == cid).video_count == 1

    scores = {2: solo.score * 10}
    boards = cast.score(pool, eval_ts=NOW, anime_scores=scores, drop_zero=True)
    derived, peer = boards[index]
    assert (derived.char_id, derived.score) == (cid, scores[2] * coeff)
    assert (derived.video_count, derived.up_count, derived.top_videos) == (0, 0, ())
    assert (derived.rank, derived.season_pct) == (1, 1)
    assert peer == replace(solo, rank=2, season_pct=0)
    for value in (scores, {2: 0}):
        rough = cast.score(pool, eval_ts=NOW, anime_scores=value)
        assert len(rough[index]) == 2
        for weekly in (True, False):
            plan = cast.search_plan(rough, weekly, anime_scores=value)
            assert {term for term, _, _ in plan} == {"同伴角色"}
    assert engine.score(SEASON, pool, eval_ts=NOW, anime_scores={2: 0}, drop_zero=True)[index] == [solo]


def test_drop_zero_before_ranking_preserves_rough_candidates(roster):
    with open_v2(roster) as con:
        con.execute("INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES(16,'a','零分角色','M')")
    cast = CharacterHeatEngine(roster).load_season(SEASON)
    pool = [_video("a", "男主角"), _video("b", "星之旅 男主角", ("D",))]
    rough = cast.score(pool, eval_ts=NOW)
    assert ("零分角色", "click", 1) in cast.search_plan(rough, False)
    males, females = cast.score(pool, eval_ts=NOW, drop_zero=True)
    assert [(e.char_id, e.rank, e.season_pct) for e in males] == [(11, 1, 1), (13, 2, 0)]
    assert not females


def test_owner_follows_video_majority_and_ties_use_default(roster):
    cast = CharacterHeatEngine(roster).load_season(SEASON)
    pool = [_video("a", "星之旅 第二季 女主角"), _video("b", "星之旅 外传 女主角")]
    assert cast.score(pool, eval_ts=NOW)[1][0].anime_id == 2
    pool.append(_video("c", "星之旅 外传 女主角", ("女主角",)))
    winner = cast.score(pool, eval_ts=NOW)[1][0]
    assert (winner.anime_id, winner.video_count) == (3, 3)


@pytest.mark.parametrize("primary,allowed", [("星旅", False), ("第二季", False),
                                            ("Season 12", False), ("远方的星光", True)])
def test_movie_primary_and_short_manual_alias(database, primary, allowed):
    store = HeatStore(database)
    store.save_alias("anime", 3, primary, origin="bili")
    store.save_alias("anime", 3, "星外")
    terms = store.load_ip_target(3, by="anime_id").search_terms
    assert "星外" in terms
    assert (primary in terms) == allowed


def test_short_core_falls_back_to_full_title():
    assert derive_search_terms("星旅 第二季：归来", "星旅", (), (), False) == ("星旅 第二季：归来",)


@pytest.mark.parametrize("root", [2, 4])
def test_cross_gender_budget_uses_raw_heat_and_caps_weight(roster, root):
    pool = [_video("shared", "星之旅 第二季 男主角 女主角"),
            replace(_video("solo", "男主角", mid=2), play=10_000 * (root**2 - 1)**2)]
    males, females = CharacterHeatEngine(roster).score_season(
        SEASON, pool, eval_ts=NOW, baseline={"p0": 0}, drop_zero=True)
    strong, dependent = males[0], females[0]
    high = min(1.0, 2**0.4 * root / (root + 1))
    low = 2**0.4 / (root + 1)
    assert high > low and high + low > 1
    solo, shared = strong.top_videos
    assert solo.bvid == "solo" and solo.contribution == 100_000 * (root**2 - 1)
    assert shared.contribution == pytest.approx(100_000 * high)
    assert strong.score == pytest.approx(solo.contribution + 100_000 * high)
    assert shared.contrib_pct == pytest.approx(shared.contribution / strong.score)
    assert dependent.score == pytest.approx(100_000 * low)
    assert dependent.top_videos[0].contrib_pct == pytest.approx(1)


def test_same_video_different_anime_keeps_full_credit(roster):
    with open_v2(roster) as con:
        con.execute("INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES(16,'b','常青角色','F')")
        con.execute("INSERT INTO appearance(anime_id,char_id) VALUES(4,16)")
    males, females = CharacterHeatEngine(roster).score_season(
        SEASON, [_video("shared", "男主角 常青角色")], eval_ts=NOW, drop_zero=True)
    assert [(e.anime_id, e.score) for e in males + females] == [(2, 100_000), (4, 100_000)]


def test_frozen_character_top_five_promotes_sixth(roster):
    pool = [_video(str(i), "星之旅 第二季 男主角 女主角", mid=i) for i in range(6)]
    males, females = CharacterHeatEngine(roster).score_season(SEASON, pool, eval_ts=NOW, drop_zero=True)
    for entry in males + females:
        assert [v.bvid for v in entry.top_videos] == ["5", "0", "1"]
        assert entry.score == pytest.approx(100_000 * (1 + 5 * 2**0.4 / 2))
        assert entry.top_videos[0].contrib_pct == pytest.approx(100_000 / entry.score)


def test_group_soft_budget_l2_evidence_and_publish(roster):
    store = HeatStore(roster)
    pool = [_video(k, "星之旅 第二季 男主角 女主角 小雪", ("D",)) for k in ("a", "b")]
    males, females = CharacterHeatEngine(roster).score_season(SEASON, pool, eval_ts=NOW)
    assert [e.char_id for e in males] == [11, 13]
    assert [e.char_id for e in females] == [12, 14]
    for e in males + females:
        assert e.score == pytest.approx(100_000 * math.sqrt(2) * 4**0.4 / 4)
        assert e.up_count == 1 and e.video_count == 2
        assert sum(v.contribution for v in e.top_videos) == pytest.approx(e.score)
        assert e.top_videos[0].contrib_pct == pytest.approx(.5)
    store.publish_char_board(1, males, females)
    store.publish_char_board(1, males, females)
    with open_v2(roster, readonly=True) as con:
        assert dict(con.execute("SELECT entity_type,count(*) FROM ranking_entry GROUP BY entity_type")) == {
            "anime": 2, "char_m": 2, "char_f": 2}
        assert con.execute("SELECT count(*) FROM ranking_top_video").fetchone()[0] == 8
        assert con.execute("SELECT entity_id FROM ranking_entry WHERE char_id=11").fetchone()[0] == "11"


def test_context_and_movie_and_exact_tag(roster):
    store = HeatStore(roster)
    store.save_alias("char", 14, "雪儿", match_mode="bare_ok")
    store.save_alias("char", 14, "小 雪", verdict="deny")
    pool = [
        _video("main", "星之旅 第二季 男主角 小雪 D", ("DVD",)),
        _video("side", "星之旅 外传 男主角 女主角", ("D",)),
        _video("letter", "星之旅 第二季", ("Ｄ",)),
        _video("bare", "雪儿"),
        _video("short", "小雪"),
    ]
    males, females = CharacterHeatEngine(roster).score_season(SEASON, pool, eval_ts=NOW)
    assert {e.char_id: [v.bvid for v in e.top_videos] for e in males + females} == {
        11: ["main"], 12: ["side"], 13: ["letter"], 14: ["bare"]}


def test_unique_short_name_and_deny_beats_bare(roster):
    store = HeatStore(roster)
    store.save_alias("char", 14, "初雪", match_mode="bare_ok")
    store.save_alias("char", 14, "初 雪", verdict="deny")
    pool = [_video("plain", "小雪"), _video("blocked", "星之旅 初雪"),
            _video("ok", "小雪", ("星之旅",))]
    _, females = CharacterHeatEngine(roster).score_season(SEASON, pool, eval_ts=NOW)
    assert [v.bvid for e in females for v in e.top_videos] == ["ok"]


def test_alias_batch_and_tag_title_union(roster, monkeypatch):
    from backend.heat import character

    store = HeatStore(roster)
    store.save_alias("char", 11, "北极星")
    store.save_alias("char", 12, "南极星")
    pool = [_video("tag", "剪辑", ("北极星", "南极星")),
            _video("title", "北极星来啦"), _video("both", "北极星", ("北极星",)),
            _video("prefix", "北极光"), _video("letter", "Ｄ", ("DVD",))]
    queries = []
    original = character.ranking_inputs

    @contextmanager
    def traced(path):
        with original(path) as con:
            con.set_trace_callback(queries.append)
            yield con

    monkeypatch.setattr(character, "ranking_inputs", traced)
    males, females = CharacterHeatEngine(roster).score_season(SEASON, pool, eval_ts=NOW)
    assert sum("FROM alias" in sql for sql in queries) == 1
    assert {e.char_id: e.video_count for e in males + females} == {11: 3, 12: 1, 13: 0, 14: 0}


def test_gilbert_needs_series_context_even_for_an_exact_tag(database):
    with open_v2(database) as con:
        con.execute("INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES(8315,'a','基尔伯特','M')")
    roster = CharacterHeatEngine(database).load_season(SEASON)
    assert roster.queries[8315] == "星之旅 基尔伯特"
    items = [_video("aph", "普鲁士", ("APHMMD", "基尔伯特")),
             _video("own", "星之旅 基尔伯特少佐"),
             _video("both", "跨作联动", ("星之旅", "基尔伯特", "APH"))]
    males, _ = roster.score(items, eval_ts=NOW)
    assert {v.bvid for v in males[0].top_videos} == {"own", "both"}


def test_two_character_context_and_global_collisions(database):
    with open_v2(database) as con:
        con.executescript("""
            INSERT INTO character(char_id,ip_id,name_cn,gender,status) VALUES
              (1,'a','五条悟','M','active'),(2,'a','大卫','M','active'),(3,'a','孙悟空','M','active'),
              (4,'a','爱丽丝','F','active'),(5,'b','爱丽丝','F','hidden');
        """)
    engine = CharacterHeatEngine(database)
    roster = engine.load_season(SEASON)
    assert roster.queries == {1: "五条悟", 2: "星之旅 大卫", 3: "星之旅 孙悟空", 4: "星之旅 爱丽丝"}
    pool = [_video("bare", "五条悟 大卫 孙悟空 爱丽丝"), _video("ip", "星之旅 大卫 孙悟空 爱丽丝")]
    males, females = roster.score(pool, eval_ts=NOW)
    assert {e.char_id: [v.bvid for v in e.top_videos] for e in males + females} == {
        1: ["bare"], 2: ["ip"], 3: ["ip"], 4: ["ip"]}
    HeatStore(database).save_alias("char", 2, "大卫", match_mode="bare_ok")
    roster = engine.load_season(SEASON)
    assert roster.queries[2] == "大卫"
    assert next(e for e in roster.score(pool, eval_ts=NOW)[0] if e.char_id == 2).video_count == 2


@pytest.mark.parametrize("cid,name,other", [(18578, "芙兰", "芙兰达"), (18578, "芙兰", "芙兰姆"),
                                             (11761, "赫萝", "赫萝老师")])
def test_character_homonym_does_not_hide_a_separate_mention(database, cid, name, other):
    with open_v2(database) as con:
        con.execute("INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES(?,'a',?,'F')", (cid, name))
    roster = CharacterHeatEngine(database).load_season(SEASON)
    pool = [_video("wrong", "星之旅 " + other), _video("both", "星之旅 " + other + " 和 " + name),
            _video("tagged", "星之旅 " + other, (name,))]
    _, females = roster.score(pool, eval_ts=NOW)
    assert {v.bvid for v in females[0].top_videos} == {"both", "tagged"}


@pytest.mark.parametrize("weekly,limit,extra", [(False, 20, 5), (True, 10, 3)])
def test_balanced_search_plan_and_prior(database, weekly, limit, extra):
    with open_v2(database) as con:
        for cid in range(1, 61):
            con.execute("INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES(?,'a',?,?)",
                        (cid, f"角色{cid:02}", "M" if cid <= 30 else "F"))
            con.execute("""
                INSERT INTO char_screen(season,anime_id,char_id,screen_score,screened_at)
                VALUES(?,2,?,?,'2026-01-01')
            """, (SEASON, cid, cid))
    roster = CharacterHeatEngine(database).load_season(SEASON)
    pool = [_video(str(cid), f"角色{cid:02}") for cid in range(1, 61)]
    plan = roster.search_plan(roster.score(pool, eval_ts=NOW), weekly)
    first = [term for term, order, page in plan if (order, page) == ("click", 1)]
    assert len(plan) == 2 * (limit + extra)
    for offset, quota in zip((0, 30), (6, 6) if weekly else (13, 12)):
        head = range(offset + 1, offset + quota + 1)
        prior = range(offset + 30, offset + 30 - (limit - quota), -1)
        assert all(f"角色{cid:02}" in first for cid in [*head, *prior])
        second = ("totalrank", 1) if weekly else ("click", 2)
        for cid in range(offset + 1, offset + extra + 1):
            assert (f"角色{cid:02}", *second) in plan


def test_character_supplement_sends_each_query_once_in_order(database):
    client = AsyncMock()
    client.search_videos.return_value = SearchResult(SearchOutcome.EMPTY, [])
    engine = HeatEngine(db_path=database, client=client)
    queries = [("山田", "click", 1), ("山田", "totalrank", 1), ("山田", "click", 2), ("蕾姆", "click", 1)]
    plan = [*queries[:2], *queries, queries[-1]]
    outcomes = asyncio.run(engine._supplement(plan, {}, 0, NOW))
    assert [(c.args[0], c.kwargs["order"], c.kwargs["page"])
            for c in client.search_videos.await_args_list] == queries
    assert outcomes == {"empty": len(queries)}


def test_char_name_substring_of_anime_title(database):
    with open_v2(database) as con:
        con.executescript("""
            INSERT INTO ip(ip_id,name_cn) VALUES('f','葬送的芙莉莲');
            INSERT INTO anime(anime_id,ip_id,ip_order,name_cn,season,start_date)
              VALUES(20,'f',2,'葬送的芙莉莲 第二季','2026-01','2026-01-01');
            INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES(201,'f','芙莉莲','F');
            INSERT INTO appearance(anime_id,char_id) VALUES(20,201);
        """)
    pool = [
        _video("op", "【葬送的芙莉莲 第二季】OP翻唱", ("葬送的芙莉莲",)),
        _video("ep", "葬送的芙莉莲 第3集全集解说", ("新番吐槽",)),
        _video("char_title", "【葬送的芙莉莲】芙莉莲大战阿乌拉名场面", ("葬送的芙莉莲",)),
        _video("char_tag", "【葬送的芙莉莲 第二季】千年精灵的孤独", ("葬送的芙莉莲", "芙莉莲")),
    ]
    _, females = CharacterHeatEngine(database).score_season(SEASON, pool, eval_ts=NOW)
    assert [e.char_id for e in females] == [201]
    assert {v.bvid for v in females[0].top_videos} == {"char_title", "char_tag"}


@pytest.mark.parametrize("name,expected", [
    ("菲伦", set()), ("高松灯", {"松灯"}), ("千早 爱音", {"早爱音", "爱音"}),
    ("牧濑红莉栖", {"濑红莉栖", "红莉栖", "莉栖"}),
    ("江户川柯南", {"户川柯南", "川柯南"}), ("丰川祥子", {"川祥子"}),
])
def test_v4_suffixes(name, expected):
    assert _suffixes(name, {"名侦探柯南"}, {"祥子"}) == expected


def test_short_tags_require_official_context_and_do_not_override_explicit_names(database):
    with open_v2(database) as con:
        con.executescript("""
            INSERT INTO ip(ip_id,name_cn) VALUES('m','BanG Dream! It''s MyGO!!!!!');
            INSERT INTO anime(anime_id,ip_id,ip_order,name_cn,season)
              VALUES(5,'m',1,'迷途之子','2023-04');
            INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES
              (31,'a','千早爱音','F'),(32,'a','三角初华','F'),(33,'a','后藤一里','F'),
              (34,'a','雪之下雪乃','F'),(35,'a','爱蜜莉雅','F'),(36,'a','丰川祥子','F');
            INSERT INTO appearance(anime_id,char_id,bgm_relation)
              SELECT 5,char_id,'主角' FROM character;
            INSERT INTO appearance(anime_id,char_id,bgm_relation)
              VALUES(4,31,'bili_inferred'),(1,31,NULL);
        """)
    store = HeatStore(database)
    store.save_alias("ip", "m", "MyGO")
    store.save_alias("anime", 5, "乐团")
    store.save_alias("anime", 5, "爱", verdict="allow")
    store.save_alias("char", 36, "祥 子", verdict="deny")
    roster = CharacterHeatEngine(database).load_season(SEASON)
    pool = [
        _video("title_ctx", "【ＭｙＧＯ】", ("爱 音", "爱音")),
        _video("tag_ctx", "剪辑", ("乐团", "爱音")),
        _video("both", "星之旅 千早爱音", ("爱音",)),
        _video("plain", "千早爱音"),
        _video("substring", "MyGO 爱音乐 大电影一里 神代雪乃 阿尔托莉雅", ("千早爱音剪辑",)),
        _video("wrong_tag", "MyGO", ("神代雪乃", "阿尔托莉雅", "一里路", "爱音乐")),
        _video("other_ip", "终末地", ("初华",)),
        _video("inferred", "常青树", ("爱音",)),
        _video("short_ctx", "爱", ("爱音",)),
        _video("partial_ctx", "剪辑", ("MyGO同人", "爱音")),
        _video("denied", "MyGO", ("祥子",)),
    ]
    _, females = roster.score(pool, eval_ts=NOW, drop_zero=True, top_k_videos=20)
    assert [(e.char_id, e.video_count) for e in females] == [(31, 4)]
    assert {v.bvid for v in females[0].top_videos} == {"title_ctx", "tag_ctx", "both", "plain"}
    assert females[0].score == pytest.approx(200_000)
    assert roster.short_plan(VideoIndex(pool), [31, 36], []) == [("爱音", "click", 1)]


def test_short_plan_counts_distinct_videos_and_excludes_collisions(database):
    with open_v2(database) as con:
        con.executescript("""
            INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES
              (31,'a','牧濑红莉栖','F'),(32,'a','孙悟空','M'),(33,'a','三角初华','F');
            INSERT INTO appearance(anime_id,char_id) VALUES(1,31),(1,32),(1,33);
        """)
    roster = CharacterHeatEngine(database).load_season(SEASON)
    pool = [
        _video("a", "星之旅", ("红莉栖", "红莉栖", "初华")),
        _video("b", "星之旅", ("莉栖",)),
        _video("c", "剪辑", ("星之旅", "莉栖")),
        _video("d", "西游记", ("悟空",)),
    ]
    index = VideoIndex(pool)
    plan = roster.short_plan(index, [31, 32], [])
    assert plan == [("莉栖", "click", 1)]
    assert roster.short_plan(index, [31, 32], plan) == []
    assert roster.short_plan(VideoIndex(pool[:2]), [31], []) == [("红莉栖", "click", 1)]
    assert not roster.score(pool, eval_ts=NOW, drop_zero=True)[0]


@pytest.mark.parametrize("period", ["seasonal", "weekly"])
def test_v4_extra_search_preserves_baseline_and_isolates_appearance(database, monkeypatch, period):
    from backend.heat import batch, scoring
    from backend.lib import timeutil
    from backend.version import HEAT_ALGO

    monkeypatch.setattr(timeutil, "ts", lambda: NOW)
    with open_v2(database) as con:
        con.executescript("""
            INSERT INTO character(char_id,ip_id,name_cn,gender) VALUES
              (31,'a','千早爱音','F'),(32,'a','三角初华','F'),(33,'a','椎名立希','F');
            INSERT INTO appearance(anime_id,char_id) VALUES(1,31),(1,32),(1,33);
        """)
    original = dict(bvid="base", title="星之旅 第二季", play=100, pubdate=NOW, duration="1:00", mid=1)
    strong = [dict(original, bvid=str(i), mid=i, title="千早爱音 三角初华" if i < 5 else "三角初华")
              for i in range(1, 6)]
    seed = dict(original, bvid="seed", mid=6, tag="爱音")
    extra = dict(original, bvid="extra", mid=7, play=10**6, tag="爱音,立希")

    async def search(term, **kwargs):
        if term == "千早爱音":
            return SearchResult(SearchOutcome.VIDEOS, [*strong, seed])
        if term == "爱音":
            return SearchResult(SearchOutcome.VIDEOS, [seed, extra])
        return SearchResult(SearchOutcome.VIDEOS, [original])

    client = AsyncMock()
    client.search_videos.side_effect = search
    result = asyncio.run(HeatEngine(db_path=database, client=client).run_season(SEASON, period_type=period))
    calls = client.search_videos.await_args_list
    assert [(c.kwargs["order"], c.kwargs["page"]) for c in calls if c.args[0] == "爱音"] == [("click", 1)]
    assert not any(c.args[0] == "立希" for c in calls)  # 不递归补搜
    assert result.algorithm_version == scoring.ALGORITHM_VERSION == batch.HEAT_ALGO == HEAT_ALGO == "heat-v4"
    assert result.baseline["p0"] == 100 and result.entries[0].video_count == 1
    assert result.stats["short_queries"] == 1 and result.stats["short_outcomes"] == {"videos": 1}
    assert result.stats["merged_videos"] == 8
    assert batch._healthy(result.stats, 0)
    assert not batch._healthy(dict(result.stats, short_outcomes={"packet": 1}), 0)
    with open_v2(database, readonly=True) as con:
        assert dict(con.execute("""
            SELECT char_id,up_count FROM ranking_entry JOIN ranking_run USING(run_id)
            WHERE period_type=? AND is_current=1 AND entity_type='char_f'
        """, (period,))) == {31: 6, 32: 5, 33: 1}
        inferred = [r[0] for r in con.execute("SELECT char_id FROM appearance WHERE bgm_relation='bili_inferred'")]
        assert inferred == ([32] if period == "seasonal" else [])
