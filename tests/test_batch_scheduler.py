"""仅使用模拟订阅、查询结果和引擎，不访问真实数据库或网络。"""
import asyncio
from contextlib import contextmanager
from datetime import date
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.heat import batch
from proxy import local_pool


def test_merge_proxies():
    node = dict(name="香港", server="a", port=443, type="ss")
    junk = "剩余流量 套餐到期 跑不起来 官网 过期 过滤掉 重置 流量 到期 网址 群组 公告 节点不通 更新订阅"
    main = {"proxies": [node, {}, None, *(dict(node, name=x, server=x) for x in junk.split())]}
    backup = {"proxies": [dict(node, name="别名"), dict(node, server="b")]}
    merged = local_pool.merge_proxies(main, backup)
    assert [p["server"] for p in merged] == ["a", "b"]
    assert [p["name"] for p in merged] == ["香港", "香港 (2)"]


def test_reuse_probes_without_spawning_or_stopping():
    nodes = [dict(port=8000, exit="192.0.2.1"), dict(port=8001, exit="")]
    with (patch.object(local_pool, "_alive", return_value=True),
          patch.object(local_pool, "_cached", return_value=nodes),
          patch.object(local_pool, "probe_nodes") as probe,
          patch.object(local_pool, "_write") as write,
          patch.object(local_pool.subprocess, "Popen") as spawn):
        with local_pool.LocalProxyPool() as pool:
            assert pool.process is None
        spawn.assert_not_called()
        probe.assert_called_once_with(nodes)
        saved = json.loads(write.call_args.args[1])
        assert [n["enabled"] for n in saved["nodes"]] == [True, False]


def _stats(pkt, videos=1):
    return dict(outcomes={"packet": pkt}, merged_videos=videos)


def test_healthy_checks_each_search_stage_and_main_videos():
    assert batch._healthy(_stats(10), 10)
    stats = dict(outcomes={"packet": 8, "error": 2}, character_outcomes={"packet": 1, "error": 9},
                 missing_first_pages=10, videos=1, merged_videos=2)
    assert batch._healthy(stats, 10)
    for change in (dict(outcomes={"packet": 8, "error": 3}),
                   dict(outcomes={"packet": 8, "error": 2, "banned": 1}),
                   dict(character_outcomes={"packet": 2, "error": 9}),
                   dict(character_outcomes={"error": "1"}), dict(missing_first_pages=11),
                   dict(videos=0), dict(merged_videos=0)):
        assert not batch._healthy(stats | change, 10)


def test_start_waits_for_listeners_and_retries_only_failed_nodes():
    nodes = [dict(port=p) for p in range(8000, 8003)]
    ports = []

    def connect(address, timeout):
        ports.append(address[1])
        if len(ports) == 1:
            raise ConnectionRefusedError
        return MagicMock()

    def probe(batch_nodes):
        assert set(ports[1:]) == {8000, 8001, 8002}
        batch_nodes[0]["exit"] = "192.0.2.1"

    with (patch.object(local_pool, "_alive", side_effect=[False, True, True]),
          patch.object(local_pool, "find_mihomo", return_value="mihomo"),
          patch.object(local_pool.Path, "exists", return_value=True),
          patch.object(local_pool, "_configured_nodes", return_value=nodes),
          patch.object(local_pool.subprocess, "Popen") as spawn,
          patch.object(local_pool.socket, "create_connection", side_effect=connect),
          patch.object(local_pool.time, "sleep"),
          patch.object(local_pool, "probe_nodes", side_effect=probe) as probes,
          patch.object(local_pool, "_write") as write):
        spawn.return_value.poll.return_value = None
        with local_pool.LocalProxyPool():
            assert [c.args[0] for c in probes.call_args_list] == [nodes, nodes[1:]]
            assert [n["enabled"] for n in nodes] == [True, True, False]
            write.assert_called_once()


def test_all_probes_failed_preserves_table():
    with (patch.object(local_pool, "_alive", return_value=True),
          patch.object(local_pool, "_cached", return_value=[dict(port=8000)]),
          patch.object(local_pool.time, "sleep"),
          patch.object(local_pool, "probe_nodes") as probe,
          patch.object(local_pool, "_write") as write):
        with pytest.raises(RuntimeError, match="所有节点"):
            with local_pool.LocalProxyPool():
                pytest.fail("不应启动空池")
        assert probe.call_count == 2
        write.assert_not_called()


def test_resume_requires_current_fresh_healthy_record():
    rows = MagicMock()
    rows.__iter__.return_value = [
        dict(season=season, created_at=created, stats_json=json.dumps(stats))
        for season, created, stats in [
            ("2020-01", "2026-01-01", _stats(10)),
            ("2020-04", "2025-12-31", _stats(0)),
            ("2020-07", "2026-01-02", _stats(11)),
            ("2020-10", "2026-01-02", _stats(0, 0)),
            ("2021-01", "2026-01-02", {}),
        ]
    ]
    with (patch.object(batch.Path, "exists", return_value=True),
          patch("backend.db_v2.v2_schema.open_v2") as connect):
        db = connect.return_value.__enter__.return_value
        db.execute.side_effect = [MagicMock(), rows]
        assert batch._completed("fake.db", "seasonal", date(2026, 1, 1), 10) == {"2020-01"}
        query, params = db.execute.call_args.args
        assert all(term in query for term in ("is_current=1", "period_type=?", "algorithm_version=?"))
        assert params == ("seasonal", batch.HEAT_ALGO)


@contextmanager
def _mock_batch(completed, results):
    speeds = []
    with (patch.object(batch.HeatStore, "__init__", return_value=None),
          patch.object(batch._GuardedStore, "db_path", "fake.db", create=True),
          patch.object(batch.HeatStore, "publish_board") as publish,
          patch.object(batch, "_completed", return_value=completed) as lookup,
          patch.object(batch, "HeatEngine") as factory,
          patch.object(batch.asyncio, "sleep", new_callable=AsyncMock) as sleep):
        engine = factory.return_value
        replies = iter(results)

        async def run(season, *, period_type):
            speeds.append(engine.concurrency)
            result = SimpleNamespace(season=season, stats=next(replies))
            factory.call_args.kwargs["store"].publish_board(result, males=[1], females=[2])
            return result

        engine.run_season = run
        engine.close = AsyncMock()
        yield speeds, publish, sleep, lookup
        if factory.called:
            engine.close.assert_awaited_once()


def test_skip_all_avoids_pool():
    with _mock_batch({"2020-01"}, []) as (speeds, *_), patch.object(local_pool, "LocalProxyPool") as pool:
        result = asyncio.run(batch.run_batch(seasons=["2020-01"], local_pool=True))
        assert result["skipped"] == ["2020-01"]
        assert not speeds
        pool.assert_not_called()


def test_retry_then_recover_and_publish_only_healthy():
    results = [_stats(21), _stats(1), _stats(0), _stats(2)]
    with _mock_batch({"2020-10"}, results) as (speeds, publish, sleep, _):
        result = asyncio.run(batch.run_batch("2020-01", "2020-10"))
        assert speeds == [24, 12, 12, 18]
        assert result["success"] == ["2020-01", "2020-04", "2020-07"]
        assert result["skipped"] == ["2020-10"]
        assert result["packets"] == 24
        assert not result["failed"]
        sleep.assert_awaited_once()
        assert [c.args[0].stats for c in publish.call_args_list] == results[1:]
        assert publish.call_args.kwargs == dict(males=[1], females=[2])


def test_force_exhausted_retries_keep_previous_board():
    with (_mock_batch({"2020-01"}, [_stats(11), _stats(0, 0)]) as (speeds, publish, sleep, lookup),
          patch.dict(os.environ, ANIHEAT_BILI_DIRECT="1"),
          patch.object(local_pool, "LocalProxyPool") as pool):
        def check_environment():
            assert os.environ["ANIHEAT_BILI_DIRECT"] == "0"

        pool.return_value.__enter__.side_effect = check_environment
        result = asyncio.run(batch.run_batch(seasons=["2020-01"], retries=1, force=True, local_pool=True))
        assert result["failed"] == ["2020-01"]
        assert speeds == [24, 12]
        lookup.assert_not_called()
        publish.assert_not_called()
        sleep.assert_awaited_once()
        pool.return_value.__exit__.assert_called_once()
        assert os.environ["ANIHEAT_BILI_DIRECT"] == "1"
