"""Deployment regressions use isolated fixtures and make no external requests."""
import asyncio
from io import BytesIO
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from backend.heat import batch
from backend.lib import bili
from backend.web import shared
from anidb import covers as cover_store
from scripts import weekly


def test_cached_board_tracks_wal_and_tuning(monkeypatch, tmp_path):
    path = tmp_path / "anime.db"
    path.touch()
    tuning = tmp_path / "tuning.json"
    tuning.write_text("{}")
    monkeypatch.setattr(shared.repo, "db_path", path)
    monkeypatch.setattr(shared.db, "TUNING_JSON", tuning)
    calls = []

    @shared.published_board
    def response(season):
        calls.append(season)
        return {"board_id": len(calls)}

    assert response("2026-10").body == b'{"boardId":1}'
    assert response("2026-10").body == b'{"boardId":1}'
    Path(str(path) + "-wal").write_bytes(b"commit")
    assert response("2026-10").body == b'{"boardId":2}'
    tuning.write_text('{"new":true}')
    assert response("2026-10").body == b'{"boardId":3}'
    assert response("2026-07").body == b'{"boardId":4}'


def test_preview_cache_tracks_original(monkeypatch, tmp_path):
    path = tmp_path / "anime.db"
    monkeypatch.setattr(shared.repo, "db_path", path)
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE anime(anime_id,cover_url)")
        con.execute("INSERT INTO anime VALUES(1,'source')")
    con.close()
    cover_store.initialize()
    buf = BytesIO()
    Image.new("RGB", (800, 1200), "red").save(buf, "PNG")
    with sqlite3.connect(cover_store.store_path()) as con:
        con.execute("INSERT INTO cover_asset VALUES(1,'image/png',?,'orig','source',800,1200,'')",
                    (buf.getvalue(),))
    con.close()
    preview = cover_store.get_asset(1, preview=True)
    assert preview[0] == "image/webp" and len(preview[1]) < len(buf.getvalue())
    assert Image.open(BytesIO(preview[1])).size == (320, 480)
    assert cover_store.get_asset(1)[1] == buf.getvalue()
    monkeypatch.setattr(cover_store, "_preview", lambda *args: None)
    assert cover_store.get_asset(1, preview=True) == preview
    with sqlite3.connect(cover_store.store_path()) as con:
        con.execute("UPDATE cover_asset SET sha256='changed'")
    con.close()
    assert cover_store.get_asset(1, preview=True) is None


def test_weekly_rejects_incomplete_groups():
    result = SimpleNamespace(period_type="weekly", entries=[1], stats={
        "outcomes": {"videos": 50}, "videos": 100, "merged_videos": 101})
    with pytest.raises(batch.SearchUnavailable):
        batch._GuardedStore(10).publish_board(result, males=[], females=[1])


def test_weekly_uses_beijing_quarter(monkeypatch):
    now = weekly.timeutil.parse("2027-01-01T04:00:00+08:00")
    monkeypatch.setattr(weekly.timeutil, "now", lambda: now)
    monkeypatch.setattr(weekly.HeatStore, "load_season_targets", lambda self, key: [1])
    run = AsyncMock(return_value={"failed": []})
    monkeypatch.setattr(weekly, "run_batch", run)
    assert weekly.main(["--check"]) == 0
    run.assert_not_called()
    assert weekly.main([]) == 0
    run.assert_awaited_once_with(seasons=["2027-01"], period="weekly",
                                 since=weekly.timeutil.parse("2027-01-01T03:30:00+08:00"), force=False)


@pytest.mark.parametrize("created, args, skipped", [
    ("2027-01-02T00:11:00+08:00", [], True),
    ("2027-01-02T00:10:00", [], True),
    ("2027-01-02T00:09:59+08:00", [], False),
    ("2027-01-02T00:11:00+08:00", ["--force"], False),
    ("invalid", [], False),
    ("2027-01-02T00:41:00+08:00", [], False),
])
def test_weekly_skip_window(monkeypatch, tmp_path, created, args, skipped):
    now = weekly.timeutil.parse("2027-01-02T00:40:00+08:00")
    monkeypatch.setattr(weekly.timeutil, "now", lambda: now)
    monkeypatch.setattr(weekly.HeatStore, "load_season_targets", lambda self, key: [1])
    path = tmp_path / "weekly.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE ranking_run(season, created_at, stats_json, is_current, period_type, algorithm_version)")
        db.execute("INSERT INTO ranking_run VALUES('2027-01', ?, ?, 1, 'weekly', ?)",
                   (created, '{"outcomes": {}, "merged_videos": 1}', batch.HEAT_ALGO))
    db.close()
    monkeypatch.setattr(batch, "_GuardedStore", lambda limit: SimpleNamespace(db_path=path))
    engine = AsyncMock()
    engine.run_season.return_value = SimpleNamespace(stats={"outcomes": {}, "merged_videos": 1})
    monkeypatch.setattr(batch, "HeatEngine", lambda **kwargs: engine)
    assert weekly.main(args) == 0
    assert engine.run_season.await_count == (0 if skipped else 1)


def test_weekly_skip_across_beijing_midnight(monkeypatch):
    now = weekly.timeutil.parse("2027-01-02T00:10:00+08:00")
    monkeypatch.setattr(weekly.timeutil, "now", lambda: now)
    since = weekly.timeutil.parse("2027-01-01T23:40:00+08:00")
    assert batch._fresh("2027-01-01T15:50:00+00:00", since)


def test_weekly_backfill_at_beijing_four(monkeypatch):
    now = weekly.timeutil.parse("2027-01-01T03:59:59+08:00")
    monkeypatch.setattr(weekly.timeutil, "now", lambda: now)
    monkeypatch.setattr(weekly.HeatStore, "load_season_targets", lambda self, key: [1])
    run = AsyncMock(return_value={"failed": []})
    monkeypatch.setattr(weekly, "run_batch", run)
    with pytest.raises(SystemExit):
        weekly.main(["--day", "2027-01-01"])
    run.assert_not_called()
    assert weekly.main(["--day", "2026-12-17"]) == 0
    cutoff = weekly.timeutil.parse("2026-12-17T04:00:00+08:00")
    run.assert_awaited_once_with(seasons=["2026-10"], period="weekly", since=cutoff.date(),
                                 force=True, cutoff_ts=int(cutoff.timestamp()))


def test_search_closes_retired_connections(monkeypatch):
    active, retired = [SimpleSession() for _ in range(2)]
    monkeypatch.setattr(bili.RoutedAioHTTPClient, "_sessions", {"active": active})
    monkeypatch.setattr(bili.RoutedAioHTTPClient, "_retired", {retired})
    asyncio.run(bili.close_sessions())
    active.close.assert_awaited_once()
    retired.close.assert_awaited_once()


class SimpleSession:
    closed = False

    def __init__(self):
        self.close = AsyncMock()
