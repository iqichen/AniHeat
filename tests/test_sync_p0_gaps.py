"""Isolated SQLite tests. All API payloads here are fixtures."""
from types import SimpleNamespace

import pytest

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.ingest import sync_p0_gaps as p0


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / "anime.db"
    init_v2_db(path)
    with open_v2(path) as con:
        con.executescript("""
            INSERT INTO ip(ip_id) VALUES('test');
            INSERT INTO anime(anime_id,mal_id,anilist_id,ip_id) VALUES(1,2,3,'test');
            INSERT INTO anime(anime_id,mal_id) VALUES(1862,56285);
            INSERT INTO sequel_label(anime_id,status) VALUES(1862,'unannounced');
        """)
        yield con


def test_checkpoint_and_exclusion(catalog, tmp_path):
    first = p0.backup(catalog, tmp_path)
    assert p0.exclude(catalog) == 1
    catalog.commit()
    assert p0.backup(catalog, tmp_path) != first
    assert p0.exclude(catalog) == 0
    assert catalog.execute("SELECT status FROM sequel_label").fetchone()[0] == "unannounced"
    with open_v2(first, readonly=True) as original:
        assert original.execute("SELECT in_kizashi FROM anime WHERE anime_id=1862").fetchone()[0] == 1
    assert catalog.execute("SELECT in_kizashi,exclude_reason FROM anime WHERE anime_id=1862").fetchone()[:] == (
        0, p0.REASON)


def test_metrics_and_shared_producer(catalog):
    stamp = "2026-12-16T12:34:56+08:00"
    catalog.execute("INSERT INTO producer(name,category) VALUES('Test','other')")
    results = {
        "jikan": {2: SimpleNamespace(observed_at=stamp, data={"data": {
            "mal_id": 2, "members": 10, "score": None, "producers": [{"mal_id": 4, "name": "Test"}]}})},
        "pixiv": {"tag": SimpleNamespace(observed_at=stamp, data={"body": {"illust": {"total": 8}}})},
        "anilist": {1: ({"popularity": 6, "favourites": 0, "studios": {"edges": [
            {"node": {"name": "Test", "isAnimationStudio": False}}]}}, stamp)},
    }
    for _ in range(2):
        p0.metrics(p0.Store(catalog), 1, {"mal_id": 2, "ip_id": "test"}, "tag", results)
    assert catalog.execute("SELECT count(*) FROM anime_metric_snapshot").fetchone()[0] == 2
    assert catalog.execute("SELECT count(*) FROM ip_metric_snapshot").fetchone()[0] == 1
    assert catalog.execute("SELECT count(*) FROM anime_producer").fetchone()[0] == 1
    assert catalog.execute("SELECT mal_producer_id,category FROM producer").fetchall()[0][:] == (4, "other")
    assert p0.state(catalog, [1], []) == dict(mal_members=[], mal_score=[1], anilist_popularity=[],
                                               anilist_favourites=[], pixiv_illusts=[], source_volumes=[])


@pytest.mark.parametrize("existing,expected", [(None, 8), (12, 12)])
def test_attach_work_without_overwriting_curated_volume(catalog, existing, expected):
    catalog.execute("INSERT INTO source_work(source_id,title,volumes) VALUES(1,'Test',?)", (existing,))
    catalog.execute("INSERT INTO anime_source(anime_id,source_id,adapted_volume) VALUES(1,1,2)")
    media = {"relations": {"edges": [{"relationType": "ADAPTATION", "node": {
        "id": 4, "type": "MANGA", "format": "MANGA", "volumes": 8, "title": {"native": "Test"}}}]}}
    store = p0.Store(catalog)
    stamp = "2026-12-16T12:34:56+08:00"
    for src in ("原创", "游戏", "小说"):
        p0.source(store, 1, {"src": src}, media, stamp)
    assert catalog.execute("SELECT anilist_id FROM source_work").fetchone()[0] is None
    for _ in range(2):
        p0.source(store, 1, {"src": "漫画"}, media, stamp)
    assert catalog.execute("SELECT anilist_id,volumes FROM source_work").fetchone()[:] == (4, expected)
    assert catalog.execute("SELECT adapted_volume FROM anime_source").fetchone()[0] == 2
    assert catalog.execute("SELECT count(*) FROM source_snapshot").fetchone()[0] == int(existing is None)
    assert p0.state(catalog, [], [1])["source_volumes"] == []
