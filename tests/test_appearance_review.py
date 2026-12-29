from contextlib import closing
from datetime import datetime, timedelta
import json
import sqlite3

import pytest

from anidb.catalog.loader import load
from backend.heat.appearance_review import main, review_appearances
from backend.heat.character import CharacterHeatEngine, CharacterRoster, VideoIndex, _candidates
from backend.heat.models import VideoRecord


@pytest.mark.parametrize("aids,title,rival,expected", [
    ({166, 167}, "海贼王 GOLD 剧场版", "黄金之心", 167),
    ({113, 241}, "柯南 Episode ONE", "纯黑的噩梦", 241),
    ({2569, 2639}, "药屋少女的呢喃 第3季", "亡妃的秘宝", 2569),
])
def test_conflicting_edition_titles_keep_a_tie(aids, title, rival, expected):
    from backend.heat.character import _edition_tiebreak

    def decide(text, tags=()):
        clip = VideoRecord("clip", 1, "UP", text, tags, 1, 200, 1, 0, 0, 0, "0:30")
        return _edition_tiebreak(VideoIndex([clip]), 0, aids)

    assert decide(title) == {expected}
    assert decide(title + rival) == aids
    assert decide(title, (rival,)) == aids
    assert decide("GOLD") == aids


def test_homonym_excludes_only_one_character_video_pair():
    def clip(bvid):
        return VideoRecord(bvid, 1, "UP", "文炼手书 泉镜花", ("镜花", "泉镜花", "文豪野犬"),
                           1, 200, 1, 0, 0, 0, "0:30")

    index = VideoIndex([clip("BV1JyeJ6CEw5"), clip("other")])
    terms = {(1, cid): {"泉镜花": True} for cid in (7614, 33)}
    hits = _candidates(index, terms, {1: {"文豪野犬"}})
    assert set(hits[0]) == {(1, 33)}
    assert set(hits[1]) == set(terms)
    roster = CharacterRoster({}, {}, terms, set(), {}, {7614: {"文豪野犬"}}, {7614: {"镜花"}})
    assert list(roster._short_hits(index, 7614)) == [("镜花", 1)]


@pytest.mark.parametrize("cid,term,fragment", [
    (8041, "圆谷光彦", "圆谷光彦的姐姐，圆谷朝美"),
    (9426, "真人", "真人大小"),
    (9426, "真人", "真人版咒术回战"),
    (9426, "真人", "AI 生成真人第三弹"),
    (8158, "莉可", "莉可丽丝"),
    (8158, "莉可", "莉可麗絲"),
    (8306, "未来", "创造属于自己的未来"),
    (8306, "未来", "创造属于自己的世界未来"),
    (11416, "山新", "山新老师配小黑"),
    (11416, "山新", "百变音怪山大王山新"),
    (2735, "小圆", "小圆外传"),
    (2735, "小圆", "超炮小圆痛失首席"),
])
def test_title_fragment_preserves_tags_separate_mentions_and_other_roles(cid, term, fragment):
    def clip(title, tags=()):
        return VideoRecord(f"{title}-{tags}", 1, "UP", title, tags, 1, 200, 1, 0, 0, 0, "0:30")

    index = VideoIndex([clip(fragment), clip(fragment, (term,)), clip(fragment + "｜" + term),
                        clip(fragment, (fragment,)), clip(fragment + "与圆神")])
    names = {term: True}
    if cid == 2735:
        names["圆神"] = True
    hits = _candidates(index, {(1, cid): names, (2, 99): {term: True}}, {1: set(), 2: set()})
    assert [i for i in range(5) if (1, cid) in hits[i]] == ([1, 2, 4] if cid == 2735 else [1, 2])
    assert all((2, 99) in hits[i] for i in range(5))


def test_other_edition_title_rejects_supplement_only():
    from types import SimpleNamespace
    from backend.heat.character import _supplement_context

    targets = {1: SimpleNamespace(ip_id="band"), 2: SimpleNamespace(ip_id="band"),
               3: SimpleNamespace(ip_id="other")}
    names = {1: {"第一部"}, 2: {"第二部"}, 3: {"异作"}}
    index = VideoIndex([VideoRecord(str(i), 1, "UP", title, (), 1, 200, 1, 0, 0, 0, "0:30")
                        for i, title in enumerate(["第一部", "第二部", "异作", "同系列"])])

    assert [i for i in range(4) if _supplement_context(
        index, i, 2, 11, targets, names, {11})] == [1, 2, 3]
    assert not _supplement_context(index, 3, 2, 11, targets, names, set())


def test_crossover_keeps_unambiguous_names_and_exact_tags():
    def clip(key, title, tags=()):
        return VideoRecord(key, 1, "UP", title, tags, 1, 200, 1, 0, 0, 0, "0:30")

    videos = [clip("mix", "凯露与初音未来"), clip("both", "初音未来与初音"),
              clip("tag", "凯露与初音ミク", ("初音",)), clip("normal", "凯露和初音"),
              clip("BV1M541187cu", "宝可梦的嘉德丽雅", ("嘉德丽雅",)),
              clip("BV1vGx4zJEJY", "琉璃的宝石", ("琉璃",))]
    terms = {(1, 9237): {"初音": False}, (1, 10): {"凯露": False},
             (2, 8307): {"嘉德丽雅": True}, (3, 10713): {"琉璃": True}}
    hits = _candidates(VideoIndex(videos), terms, {1: set(), 2: set(), 3: set()})
    assert set(hits[0]) == {(1, 10)}
    assert all((1, 9237) in hits[i] for i in (1, 2, 3))
    assert not hits.get(4) and not hits.get(5)
    preview = VideoIndex([clip("preview", "迷宫饭、异修罗"),
                          clip("cast", "迷宫饭的修罗遇上异修罗")])
    matches = _candidates(preview, {(1, 10767): {"修罗": False}}, {1: {"迷宫饭"}})
    assert not matches.get(0) and (1, 10767) in matches[1]
    cells = VideoIndex([clip("regulatory", "调节T细胞"), clip("both", "调节性T细胞和杀手T细胞"),
                        clip("tagged", "调节T细胞", ("T细胞",))])
    matches = _candidates(cells, {(1, 8552): {"t细胞": False}}, {1: {"工作细胞"}})
    assert not matches.get(0) and (1, 8552) in matches[1] and (1, 8552) in matches[2]


def test_appearance_review_preserves_legacy_and_filters_stale_owners(split_catalog, tmp_path, capsys):
    f = tmp_path / "review.jsonl"
    feed = dict(anime_id=1, bgm_id=101, field="character_appearance_evidence",
                event_date=None, published_at=None, observed_at="2024-01-12T00:00:00Z",
                source_url="https://example.invalid/context", license="test")
    f.write_text("".join(json.dumps(dict(feed, key=str(cid), value=dict(
        char_id=cid, bgm_char_id=cid + 200, relation="客串", scope="anime_edition",
        evidence_type="cameo_with_audience", quarterly_reference={"season": "2024-01"}
    ))) + "\n" for cid in (11, 12, 13)), encoding="utf-8")
    with closing(sqlite3.connect(split_catalog.catalog)) as con:
        con.execute("BEGIN")
        assert load(con, {"audience": f}) == {"audience": 3}
        con.commit()
    rows = review_appearances(1)
    assert [r["char_id"] for r in rows] == [11]
    assert rows[0]["catalog_relation"] == "主角"
    detail, = rows[0]["evidence"]
    assert (detail["relation"], detail["season"]) == ("客串", "2024-01")
    t = datetime.fromisoformat(detail["loaded_at"])
    assert review_appearances(1, known_at=t - timedelta(microseconds=1))[0]["evidence"] == []
    assert review_appearances(1, known_at=t) == rows
    main(["1", "--char-id", "11", "--known-at", t.isoformat()])
    assert json.loads(capsys.readouterr().out) == rows
    main(["1", "--char-id", "12"])
    assert json.loads(capsys.readouterr().out) == []
    with closing(sqlite3.connect(split_catalog.catalog)) as con:
        con.execute("UPDATE character SET bgm_char_id=999 WHERE char_id=11")
        con.commit()
    assert review_appearances(1)[0]["evidence"] == []


def test_unlisted_cameo_is_separate_from_the_official_cast(split_catalog, tmp_path):
    source = tmp_path / "unlisted.jsonl"
    row = dict(anime_id=1, bgm_id=101, field="character_appearance_evidence",
               key="13", event_date=None, published_at=None, observed_at="2024-01-12T00:00:00Z",
               source_url="https://example.invalid/credit", license="test",
               value=dict(char_id=13, bgm_char_id=213, scope="anime_edition", relation="观众印象",
                          evidence_type="ending_teaser", season="2024-01", bvid="BVexample"))
    source.write_text(json.dumps(row) + "\n", encoding="utf-8")
    with closing(sqlite3.connect(split_catalog.catalog)) as con:
        con.execute("UPDATE character SET is_popular=1 WHERE char_id=13")
        load(con, {"audience": source})
        con.commit()
    with closing(sqlite3.connect(split_catalog.heat)) as heat:
        heat.execute("INSERT OR IGNORE INTO eligible_character VALUES(13)")
        heat.commit()
    entry, = [r for r in review_appearances(1) if r["char_id"] == 13]
    assert not entry["catalogued"] and entry["catalog_relation"] is None
    assert entry["evidence"][0]["video_url"] == "https://www.bilibili.com/video/BVexample"
    with closing(sqlite3.connect(split_catalog.heat)) as heat:
        heat.execute("DELETE FROM eligible_character WHERE char_id=13")
        heat.commit()
    assert not any(r["char_id"] == 13 for r in review_appearances(1))


def test_supplement_requires_edition_evidence_and_respects_time_and_scope(split_catalog, tmp_path, monkeypatch):
    from backend.heat import character

    engine = CharacterHeatEngine()
    source = tmp_path / "edition.jsonl"
    value = dict(char_id=13, bgm_char_id=213, scope="anime_edition", relation="客串",
                 evidence_type="subject_character", role=3, evidence_grade="community_archive")
    row = dict(anime_id=1, bgm_id=101, field="character_appearance_evidence", key="13",
               event_date=None, published_at=None, observed_at="2024-01-12T00:00:00Z",
               source_url="https://example.invalid/credit", license="test", value=value)

    def append(feed, item):
        source.write_text(json.dumps(item) + "\n", encoding="utf-8")
        with closing(sqlite3.connect(split_catalog.catalog)) as db:
            db.execute("UPDATE character SET is_popular=1 WHERE char_id=13")
            assert load(db, {feed: source}) == {feed: 1}
            db.commit()

    with closing(sqlite3.connect(split_catalog.heat)) as db:
        db.execute("INSERT OR IGNORE INTO eligible_character VALUES(13)")
        db.commit()
    assert (1, 13) not in engine.load_season("2024-01").terms
    append("audience", dict(row, value=dict(value, evidence_type="ending_teaser"),
                            source_url="https://www.bilibili.com/video/BVexample"))
    assert (1, 13) not in engine.load_season("2024-01").terms
    append("archive", row)
    extra = next(r for r in review_appearances(1) if r["char_id"] == 13)
    stamp = datetime.fromisoformat(next(r["loaded_at"] for r in extra["evidence"] if r["independent"]))
    assert (1, 13) not in engine.load_season("2024-01", known_at=stamp-timedelta(microseconds=1)).terms
    roster = engine.load_season("2024-01", known_at=stamp)
    assert (1, 13) in roster.terms and roster.evidence_only == {13}
    assert (1, 13) not in roster.feedback_roster().terms and 13 not in roster.feedback_roster().people
    monkeypatch.setitem(character.SELF_TITLED_COEFFICIENTS, 13, 0.5)
    assert not roster._self_titled_scores({1: 500})
    append("episode", dict(row, field="character_appearance_event", event_date="2024-04-01",
                           value=dict(value, date_scope="confirmed_episode_only")))
    assert (1, 13) not in engine.load_season("2024-01").terms
    with closing(sqlite3.connect(split_catalog.heat)) as db:
        db.execute("""INSERT INTO char_screen(season,anime_id,char_id,decision,screened_at)
                      VALUES ('2024-01',1,13,'drop','2024-01-01')""")
        db.commit()
    assert (1, 13) not in engine.load_season("2024-01", known_at=stamp).terms
