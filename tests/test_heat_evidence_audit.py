"""隔离样本验证热度解释和只读审计。"""
from datetime import datetime, timezone

import pytest

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.heat.models import ScoredEntry, VideoRecord
from backend.heat.scoring import WEEKLY_HALF_DAYS, score_videos
from backend.heat.store import HeatStore
from scripts.audit_heat_evidence import audit

NOW = 1_790_000_000


def _video(key, mid, days):
    return VideoRecord(key, mid, "UP", "投稿", (), NOW - days * 86400, 100, 0, 0, 0, 0, "1:00")


def _score(*videos):
    return score_videos(videos, {"p0": 0}, half_days=WEEKLY_HALF_DAYS, eval_ts=NOW)


def test_weekly_halves_at_seven_days_and_keeps_the_tail():
    score, n, ups, clips = _score(_video("new", 1, 0), _video("week", 2, 7), _video("older", 3, 14))
    assert (n, ups) == (3, 3)
    assert [v.contribution for v in clips] == pytest.approx([10_000, 5_000, 2_000])
    assert score == pytest.approx(17_000)
    assert [v.contrib_pct for v in clips] == pytest.approx([10/17, 5/17, 2/17])


def _batch(con, rid, hours=0, *, current=False, status="published"):
    stamp = datetime.fromtimestamp(NOW - hours * 3600, timezone.utc).isoformat()
    con.execute("""
        INSERT INTO ranking_run(run_id,season,period_type,period_key,as_of,half_days,
                                algorithm_version,created_at,is_current,status)
        VALUES(?, '2026-07','weekly','test',?,7,'heat-v4',?,?,?)
    """, (rid, stamp, stamp, current, status))


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "audit.db"
    init_v2_db(path)
    with open_v2(path) as con:
        con.execute("INSERT INTO ip(ip_id) VALUES('ip')")
        con.execute("INSERT INTO anime(anime_id,ip_id) VALUES(1,'ip')")
        _batch(con, 4, current=True)
        # 4 稿，3 组 UP。两条无账号的投稿分别成组，最旧的一条不在 Top 3 内。
        score, n, ups, clips = _score(_video("a", 1, 0), _video("b", 1, 30),
                                      _video("c", 0, 8), _video("d", 0, 15))
        HeatStore._write_entry(con, 4, "anime", ScoredEntry(
            1, None, "ip", "番剧", score, 1, 1, n, ups, top_videos=clips))
        yield con


def test_partial_evidence_does_not_reweight_or_duplicate_shared_video(db):
    db.execute("INSERT INTO character(char_id,name_cn) VALUES (2,'角色')")
    db.execute("""
        INSERT INTO ranking_entry(run_id,entity_type,entity_id,anime_id,char_id,title,
                                  rank,score,season_pct,video_count,up_count)
        VALUES(4,'char_f','2',1,2,'角色',1,1,1,1,1)
    """)
    db.execute("""
        INSERT INTO ranking_top_video(run_id,entity_type,entity_id,position,bvid,title,play,
                                      pubdate,contribution,contrib_pct)
        SELECT 4,'char_f',2,1,bvid,title,play,pubdate,1,1 FROM ranking_top_video WHERE bvid='d'
    """)
    db.execute("PRAGMA query_only=ON")
    report = audit(db)
    assert not report["issues"]
    assert report["totals"]["current/weekly/anime"]["partial"] == 1
    assert report["totals"]["current/weekly/char_f"]["complete"] == 1
    tail = report["batches"][0]["weekly_tail"]
    assert tail["retained"] == 4 and tail["unique_bvids"] == 3
    assert tail["over_7_days"] == dict(retained=3, unique_bvids=2, entries=2, leading=1)
    assert tail["over_14_days"] == dict(retained=2, unique_bvids=1, entries=2, leading=1)


@pytest.mark.parametrize("mutation,error", [
    ("UPDATE ranking_top_video SET contrib_pct=1 WHERE position=1", "share_denominator"),
    ("UPDATE ranking_top_video SET bvid='a' WHERE position=3", "duplicate_bvid"),
    ("UPDATE ranking_top_video SET position=9 WHERE position=3", "contribution_order"),
    ("UPDATE ranking_top_video SET entity_id=2 WHERE position=3", "orphan_video"),
    ("UPDATE ranking_top_video SET pubdate=9999999999 WHERE position=3", "video_metadata"),
    ("UPDATE ranking_entry SET rank=2", "rank_order"),
    ("UPDATE ranking_entry SET up_count=1", "uploader_count"),
    ("DELETE FROM ranking_top_video", "unexpected_retention"),
])
def test_corrupt_evidence_is_located_by_batch_and_entity(db, mutation, error):
    db.execute(mutation)
    issues = audit(db)["issues"]
    assert any(i["run_id"] == 4 and i["entity"][0] == "anime" and error in i["errors"]
               for i in issues)


def test_derived_character_is_separate_from_unscored_samples(db):
    db.execute("INSERT INTO character(char_id,name_cn) VALUES (11613,'尼古喵喵')")
    db.execute("""
        INSERT INTO ranking_entry(run_id,entity_type,entity_id,anime_id,char_id,title,
                                  rank,score,season_pct,video_count,up_count)
        SELECT 4,'char_f','11613',1,11613,'尼古喵喵',1,score*0.6,1,0,0 FROM ranking_entry
    """)
    db.execute("""
        INSERT INTO ranking_entry(run_id,entity_id,title,rank,score,season_pct,video_count,up_count)
        VALUES(4,'2','无直接命中',2,0,0,5,2), (4,'3','无样本',3,0,0,0,0)
    """)
    report = audit(db)
    assert not report["issues"]
    assert report["totals"]["current/weekly/char_f"]["derived"] == 1
    anime = report["totals"]["current/weekly/anime"]
    assert anime["zero_with_samples"] == anime["empty"] == 1
    db.execute("UPDATE ranking_entry SET score=1 WHERE entity_type='char_f'")
    report = audit(db)
    assert not report["issues"]
    assert report["warnings"] == [
        dict(run_id=4, entity=("char_f", "11613"), reason="unverified_no_samples")]


@pytest.mark.parametrize("gap,expected", [(12, 1), (11, 2)])
def test_current_weekly_delta_uses_available_comparison_only(db, gap, expected):
    # 3 是草稿，5 是在 4 之后补跑的旧榜。若没有满 12 小时的版本，回退到 2。
    for rid, hours in ((1, gap), (2, 2), (3, 13), (5, 14)):
        _batch(db, rid, hours, status="draft" if rid == 3 else "published")
        db.execute("""
            INSERT INTO ranking_entry(run_id,entity_id,title,rank,score,season_pct)
            VALUES(?,'1','番剧',1,0,1)
        """, (rid,))
    db.execute("UPDATE ranking_entry SET rank_delta=0 WHERE run_id=4")
    report = audit(db)
    assert report["warnings"] == []
    batch = next(b for b in report["batches"] if b["run_id"] == 4)
    comparison = batch["weekly_comparison"]
    assert comparison["candidate"]["run_id"] == expected
    assert comparison["mismatches"] == []  # 旧分为零，涨幅不可算
    db.execute("UPDATE ranking_entry SET score_change_pct=0 WHERE run_id=4")
    report = audit(db)
    assert report["warnings"] == [
        dict(run_id=4, reason="weekly_comparison_not_reproduced", count=1)]
    batch = next(b for b in report["batches"] if b["run_id"] == 4)
    assert batch["weekly_comparison"]["mismatches"] == [("anime", "1")]
