import sqlite3
from contextlib import closing

import pytest

from scripts.maintenance.video_review import review


def test_video_review_keeps_run_specific_evidence_and_current_filter():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            ATTACH ':memory:' AS heat;
            CREATE TABLE video(bvid,title,author,mid,pubdate,observed_at,source);
            CREATE TABLE heat.ranking_run(run_id,season,period_type,as_of,created_at,status,
                                          is_current,algorithm_version);
            CREATE TABLE heat.ranking_entry(run_id,entity_type,entity_id,anime_id,char_id,title,rank);
            CREATE TABLE heat.ranking_top_video(run_id,entity_type,entity_id,bvid,position,title,
                                                author,mid,play,pubdate,contribution,contrib_pct);
            INSERT INTO heat.ranking_run VALUES
                (1,'2024-07','seasonal','a','b','published',0,'v1'),
                (2,'2024-07','seasonal','c','d','published',1,'v2');
            INSERT INTO heat.ranking_entry VALUES
                (1,'char_m','8987',862,8987,'哪吒',12),
                (2,'anime','862',862,NULL,'电影',5);
            INSERT INTO heat.ranking_top_video VALUES
                (1,'char_m','8987','BV1SJ411w7SY',1,'旧标题','UP',1,123,100,5,0.3),
                (2,'anime','862','BV1SJ411w7SY',1,'新标题','UP',1,456,100,7,0.1);
            PRAGMA query_only=ON;
        """)
        changes = db.total_changes
        bv = "BV1SJ411w7SY"
        old, new = review(db, bv)["retained_entries"]
        assert old["current_character_exclusion"] and not new["current_character_exclusion"]
        assert old["play"] == 123 and new["play"] == 456
        assert new["video_title"] == "新标题" and new["run_created_at"] == "d"
        assert review(db, bv, current_only=True)["retained_entries"] == [new]
        assert review(db, "BV1tx411o7HE")["retained_entries"] == []
        with pytest.raises(ValueError):
            review(db, "invalid BV")
        assert db.total_changes == changes
