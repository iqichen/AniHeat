from contextlib import closing
from dataclasses import replace
import json
import sqlite3

import pytest

from anidb.catalog.loader import load
from backend.heat.appearance_review import audience_video_keys
from backend.heat.character import CharacterRoster, VideoIndex, _supplement_context
from backend.heat.models import AnimeTarget, ScoredEntry, TopVideoEvidence, VideoRecord
from backend.heat.store import HeatStore


def test_frozen_video_is_the_only_claim_source(split_catalog, tmp_path):
    bv = "BV1tx411o7HE"
    evidence = dict(anime_id=1, bgm_id=101, field="character_appearance_evidence",
                    key="13", observed_at="2025-01-01T00:00:00Z", published_at=None,
                    event_date=None, license="test",
                    source_url=f"https://m.bilibili.com/video/{bv}/?p=1",
                    value=dict(char_id=13, bgm_char_id=213, relation="观众印象"))
    source = tmp_path / "feedback.jsonl"
    source.write_text(json.dumps(evidence) + "\n", encoding="utf8")
    video = TopVideoEvidence(bv, "主名命中", "作者", 17, 500, 100, 5, 1)
    entry = ScoredEntry(1, 213, "fixture:1", "角色", 10, 1, 1, 8, 5,
                        top_videos=(video,), char_id=13)
    with closing(sqlite3.connect(split_catalog.catalog)) as db:
        db.execute("BEGIN")
        load(db, {"audience": source})
        db.execute("""CREATE TABLE IF NOT EXISTS fact_claim(
            id INTEGER PRIMARY KEY, entity_type, entity_id, field, value,
            source_url, observed_at, status,
            UNIQUE(entity_type,entity_id,field,value,source_url))""")
        assert audience_video_keys(db, {1, 2}) == {(1, 13, bv)}
        assert HeatStore.sync_appearances_from_heat(db, [entry], []) == 0
        for top in ((), (replace(video, bvid="bad"),)):
            assert HeatStore.sync_appearances_from_heat(db, [replace(entry, top_videos=top)], []) == 0
        other = replace(entry, top_videos=(replace(video, bvid="BV1hz4y1A7M1"),))
        assert HeatStore.sync_appearances_from_heat(db, [other], []) == 1
        assert HeatStore.sync_appearances_from_heat(db, [other], []) == 0
        assert db.execute("SELECT entity_id,source_url,status FROM fact_claim").fetchall() == [
            ("1/13", "https://www.bilibili.com/video/BV1hz4y1A7M1", "pending")]
        assert db.execute("SELECT 1 FROM appearance WHERE anime_id=1 AND char_id=13").fetchone() is None


def test_feedback_tie_is_not_edition_evidence():
    targets = {i: AnimeTarget(i, 100+i, "same", "星之旅", f"星之旅第{i}季", "",
                              "TV", None, "2024-01", False, ("星之旅",)) for i in (1, 2)}
    person = dict(anime_id=1, name_cn="小月", bgm_char_id=31, gender="F")
    roster = CharacterRoster(targets, {7: person}, {(i, 7): {"小月": True} for i in targets},
                             set(), {}, {}, {})
    clip = VideoRecord("BV1hz4y1A7M1", 12, "UP", "星之旅 小月", (), 100, 5000, 50, 20, 1, 2, "1:00")
    def run(video, feedback):
        _, (entry,) = roster.score([video], eval_ts=100, include_shorts=False, top_k_videos=1,
                                   merge_identities=False, feedback=feedback)
        return entry

    display = run(clip, False)
    frozen = run(clip, True)
    assert display.top_videos and frozen.score == display.score and not frozen.top_videos
    tied_to_second = run(replace(clip, title="星之旅第2季 小月"), True)
    assert tied_to_second.anime_id == 2 and tied_to_second.top_videos[0].bvid == clip.bvid


@pytest.mark.parametrize("aid,cid,bv", [
    (1324, 10459, "BV1Rb4y1Y7Pw"), (1865, 11136, "BV1pM4m1S7dg"),
])
def test_supplement_exclusions_do_not_suppress_other_roles(aid, cid, bv):
    clip = VideoRecord(bv, 1, "UP", "同系列", (), 100, 500, 5, 0, 0, 0, "1:00")
    index = VideoIndex([clip, replace(clip, bvid="BV1hz4y1A7M1")])
    assert not _supplement_context(index, 0, aid, cid, {}, {aid: set()}, {cid})
    assert _supplement_context(index, 1, aid, cid, {}, {aid: set()}, {cid})
    assert _supplement_context(index, 0, aid, 10, {}, {aid: set()}, {10})
