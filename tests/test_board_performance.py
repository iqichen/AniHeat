"""Query-shape and cache regressions, without timing thresholds or production writes."""
import json
import os
from unittest.mock import Mock

import pytest

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.heat import HeatStore
from backend.heat.models import ScoredEntry
from backend.heat_index import repository
from backend.web import shared
from backend.web.routers import anime, heat


@pytest.fixture
def index(tmp_path):
    path = tmp_path / "boards.db"
    init_v2_db(path)
    with open_v2(path) as con:
        con.executescript("""
            INSERT INTO ip(ip_id) VALUES ('ip');
            INSERT INTO anime(anime_id,bgm_id,name_cn,cover_url,ip_id) VALUES (1,17,'番剧','cover','ip');
            INSERT INTO character(char_id,name_cn,cover_url) VALUES
                (1,'同名','icon'),(2,'同名','no_icon_subject.png');
            INSERT INTO ranking_run(run_id,season,period_type,period_key,as_of,half_days,algorithm_version,created_at)
                VALUES (1,'2026-10','weekly','week1','2026-11-01',7,'test','2026-11-01');
            INSERT INTO ranking_entry(run_id,entity_type,entity_id,anime_id,char_id,title,rank,score,season_pct,flags_json)
                VALUES (1,'anime','1',1,NULL,'番剧',1,9,1,'["NEW"]'),
                       (1,'anime','unknown',NULL,NULL,'未匹配',2,4,0,'[]'),
                       (1,'char_m','1',1,1,'同名',1,3,1,'[]'),
                       (1,'char_f','2',1,2,'同名',1,7,1,'[]');
            INSERT INTO ranking_top_video(run_id,entity_type,entity_id,position,bvid,title,contribution,contrib_pct)
                VALUES (1,'anime',1,2,'BV2','后',2,0.2),(1,'anime',1,1,'BV1','先',3,0.3),
                       (1,'char_m',1,1,'BVM','男',1,0.5),(1,'char_f',2,1,'BVF','女',1,1);
        """)
    return repository.HeatIndexRepository(path)


@pytest.mark.parametrize("alias,kind", [("ANIMES", "anime"), ("m", "male"), ("females", "female")])
def test_single_board_matches_all_groups(index, alias, kind):
    all_boards = index.get_boards("2026-10", "weekly")
    selected = index.get_board("2026-10", alias, "weekly")
    assert selected["board_type"] == alias
    assert selected["rows"] == all_boards[kind]
    for key, value in all_boards.items():
        if key not in ("anime", "male", "female"):
            assert selected[key] == value
    assert [selected[name + "_count"] for name in ("anime", "male", "female")] == [2, 1, 1]
    assert selected["curve_as_of"] is selected["curve_model_version"] is None
    assert all(row["p_total"] is None for row in selected["rows"])
    if kind == "anime":
        first, second = selected["rows"]
        assert [v["bvid"] for v in first["top_videos"]] == ["BV1", "BV2"]
        assert first["flags"] == ["NEW"] and second["top_videos"] == []
    else:
        assert selected["rows"][0]["top_videos"][0]["bvid"] == ("BVM" if kind == "male" else "BVF")


def test_single_board_skips_sibling_rows_and_videos(index):
    # If either unrelated record is materialized, JSON or UTF-8 decoding fails.
    with open_v2(index.db_path) as con:
        con.execute("UPDATE ranking_entry SET flags_json='invalid' WHERE entity_type='anime'")
        con.execute("UPDATE ranking_top_video SET title=CAST(x'80' AS TEXT) WHERE entity_type='char_f'")
    result = index.get_board("2026-10", "male", "weekly")
    assert result["anime_count"] == 2 and result["female_count"] == 1
    assert result["rows"][0]["top_videos"][0]["bvid"] == "BVM"


def test_covers_and_batch_share_the_board_transaction(index, monkeypatch):
    monkeypatch.setattr(shared.repo, "db_path", index.db_path)
    monkeypatch.setattr(anime, "database", Mock(side_effect=AssertionError("extra cover query")))
    read = Mock(wraps=repository.read_only)
    batch = Mock(wraps=repository.latest_curve_meta)
    monkeypatch.setattr(repository, "read_only", read)
    monkeypatch.setattr(repository, "latest_curve_meta", batch)
    for kind, url in (("anime", "/api/cover/1?preview=1"),
                      ("male", "/api/cover/character/1?preview=1"), ("female", None)):
        result = json.loads(heat.board("2026-10", kind, "weekly").body)
        assert result["rows"][0]["coverUrl"] == url
        if kind == "anime":
            assert result["rows"] == result["entries"]
            assert result["rows"][0]["nameCn"] == "番剧"
            assert result["rows"][1]["coverUrl"] is result["rows"][1]["nameCn"] is None
        else:
            assert "nameCn" not in result["rows"][0]
    weekly = heat.weekly_board("2026-10", limit=1)
    assert len(weekly["rows"]) == 1 and weekly["rows"][0]["cover_url"] == "/api/cover/1"
    assert read.call_count == batch.call_count == 4


@pytest.mark.parametrize("day,version,expected", [
    (None, None, ("2026-11-03", "new", .6)),
    ("2026-11-01", None, ("2026-11-01", "z", .4)),
    ("2026-11-01", "missing", ("2026-11-01", "z", .4)),
    ("2026-11-01", "a", ("2026-11-01", "a", .2)),
    ("2026-11-02", "a", None),
])
def test_active_batch_and_lexicographic_fallback(index, day, version, expected):
    with open_v2(index.db_path) as con:
        con.executemany("""
            INSERT INTO curve_snapshot(as_of,model_version,p_total,anime_id,announced,status,
                                       window_start,window_end,window_prob)
            VALUES (?,?,?,1,0,'pending','2026-11-04','2026-12-03',.1)
        """, [("2026-11-01", "a", .2), ("2026-11-01", "z", .4), ("2026-11-03", "new", .6)])
        for key, value in (("active_day", day), ("curve_active_version", version)):
            if value is not None:
                con.execute("INSERT INTO echo_meta(key,value) VALUES (?,?)", (key, value))
    board = index.get_board("2026-10", period="weekly")
    assert index.get_latest_curve_meta() == (expected[:2] if expected else None)
    assert (board["curve_as_of"], board["curve_model_version"], board["rows"][0]["p_total"]) == (
        expected or (None, None, None))
    snapshot = index.get_curve_snapshot(17)
    windows = index.get_golden_windows()
    if expected:
        assert snapshot["p_total"] == windows[0]["p_total"] == expected[2]
    else:
        assert snapshot is None and windows == []


def test_cached_board_tracks_both_published_databases(tmp_path, monkeypatch):
    monkeypatch.setattr(shared.repo, "db_path", tmp_path / "catalog.db")
    monkeypatch.setattr(shared, "HEAT", tmp_path / "heat.db")
    monkeypatch.setattr(shared, "ECHO", tmp_path / "echo.db")
    calls = []

    @shared.published_board
    def view():
        calls.append(1)
        return {"top_videos": [{"p_next_30": len(calls), "historyPct": 0.5}]}

    for i, filename in enumerate(("heat.db", "echo.db", "heat.db-wal", "echo.db-wal"), 1):
        assert json.loads(view().body) == {"topVideos": [{"pNext30": i, "historyPct": 0.5}]}
        assert view().body == view().body
        assert len(calls) == i
        (tmp_path / filename).write_bytes(b"new publication")
    assert json.loads(view().body)["topVideos"][0]["pNext30"] == 5


def test_same_run_character_republication_rebuilds_percentiles(index):
    store = HeatStore(index.db_path)
    for scores in ((50, 20), (90, 80)):
        entries = [ScoredEntry(1, 17, "ip", "同名", score, i, 2 - i, 1, 1, char_id=i)
                   for i, score in enumerate(scores, 1)]
        store.publish_char_board(1, entries, [])
        board = index.get_board("2026-10", "male", "weekly")
        stage = index.get_stage(period="weekly")
        assert board["board_id"] == stage["board_id"] == 1
        for rows in (board["rows"], stage["male"]):
            assert [(r["score"], r["historyPct"]) for r in rows] == [(scores[0], 1), (scores[1], 0)]
        assert index.get_char_history(2, period="weekly")[0]["historyPct"] == 0


def test_changed_version_during_read_does_not_poison_cache(index, monkeypatch):
    version = Mock(side_effect=["before", "after"])
    monkeypatch.setattr(index, "_score_version", version)
    assert index.get_board("2026-10", period="weekly")["anime_count"] == 2
    assert not index._score_cache


def test_atomic_restore_with_same_size_and_mtime_invalidates_cache(tmp_path, monkeypatch):
    source, replacement = tmp_path / "heat.db", tmp_path / "replacement.db"
    source.write_bytes(b"old")
    replacement.write_bytes(b"new")
    stamp = source.stat().st_mtime_ns
    os.utime(replacement, ns=(stamp, stamp))
    if source.samefile(replacement):
        pytest.skip("filesystem does not expose distinct file identities")
    monkeypatch.setattr(shared, "HEAT", source)

    @shared.published_board
    def view():
        return {"data": source.read_text()}

    assert json.loads(view().body)["data"] == "old"
    replacement.replace(source)
    assert source.stat().st_mtime_ns == stamp
    assert json.loads(view().body)["data"] == "new"
