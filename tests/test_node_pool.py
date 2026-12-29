"""节点池调度测试（不请求 B站）：python -m pytest tests/test_node_pool.py  或  python tests/test_node_pool.py"""
import asyncio
import json
import os
import sys
import tempfile
import time
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backend.lib import node_pool as npl  # noqa: E402
from backend.lib import bili  # noqa: E402


def _pool(n=3):
    nodes = [npl.Node(f"n{i}", f"http://127.0.0.1:{9000 + i}") for i in range(n)]
    return npl.NodePool(nodes)


class _Fetcher(bili.BiliBiliFetcher):
    """只换掉真正发请求那一步：behaviour(proxy) 决定成功 / 超时 / 412 / 空包。"""

    def __init__(self, behaviour):
        self.sem = asyncio.Semaphore(8)
        self.behaviour = behaviour
        self.calls = []

    async def _load_search_page(self, keyword, page, order):
        proxy = npl.current_proxy.get()
        self.calls.append(proxy)
        return await self.behaviour(proxy)


def _run(coro):
    return asyncio.run(coro)


async def _fake_identity(node):
    return {"name": node.name, "ua": "UA-" + node.name, "buvid3": "b3-" + node.name, "buvid4": "b4-" + node.name}


bili.node_identity = _fake_identity   # 调度测试不去要 buvid
npl.RAMP_GAP_START = npl.RAMP_GAP_MIN = 0.0   # 调度测试不爬坡（爬坡单独测）


def test_shared_exit_shares_bucket_and_offline_dropped():
    async def main():
        pool = _pool(4)
        ips = {"n0": "1.1.1.1", "n1": "1.1.1.1", "n2": "2.2.2.2", "n3": None}

        async def echo(node):
            return ips[node.name]
        await pool.refresh_exits(echo)
        n0, n1, n2, n3 = pool.nodes[:4]
        assert n0.bucket is n1.bucket and n0.bucket is not n2.bucket
        assert n3.offline and not n3.free(time.monotonic())
        n0.inflight = npl.NODE_MAX_INFLIGHT
        assert not n1.free(time.monotonic())   # 同出口：在途数共用
        assert "3 个节点 → 2 个出口 IP" in pool.exit_summary()
        ips["n3"] = "3.3.3.3"
        await pool.refresh_exits(echo)
        assert not n3.offline
    _run(main())


def test_ramp_spreads_dispatch():
    async def main():
        old = npl.RAMP_GAP_START, npl.RAMP_GAP_MIN, npl.JITTER
        npl.RAMP_GAP_START, npl.RAMP_GAP_MIN, npl.JITTER = 0.05, 0.05, 0.0
        try:
            pool = _pool(6)
            t0 = time.monotonic()
            got = await asyncio.gather(*(pool.acquire(3) for _ in range(5)))
            assert len(got) == 5 and time.monotonic() - t0 >= 0.18
        finally:
            npl.RAMP_GAP_START, npl.RAMP_GAP_MIN, npl.JITTER = old
    _run(main())


def test_priority_jumps_queue():
    async def main():
        pool = _pool(2)
        order = []

        async def job(prio, tag):
            node = await pool.acquire(prio)
            order.append(tag)
            await asyncio.sleep(0.02)
            pool.release(node, True)
        tasks = [asyncio.create_task(job(3, f"L{i}")) for i in range(20)]
        await asyncio.sleep(0.2)
        tasks += [asyncio.create_task(job(2, "C")), asyncio.create_task(job(1, "D"))]
        await asyncio.gather(*tasks)
        assert order.index("D") < order.index("C")
        assert order.index("D") < 20 and sum(t.startswith("L") for t in order[order.index("D"):]) > 0
    _run(main())


def test_timeout_cools_node_and_retries_elsewhere():
    async def main():
        npl._pool = _pool(3)
        old = npl.REQUEST_TIMEOUT
        npl.REQUEST_TIMEOUT = 0.2
        try:
            async def behaviour(proxy):
                if proxy.endswith(":9000"):
                    await asyncio.sleep(5)      # 死节点：一直不回
                return [{"x": 1}], "videos"
            f = _Fetcher(behaviour)
            bili._probe_started = True
            # 让 n0 先被选中
            for n in npl._pool.nodes[1:]:
                n.inflight = 1
            res = await asyncio.wait_for(f._request_page("k", 1, "o"), 5)
            assert res[1] == "videos"
            n0 = npl._pool.nodes[0]
            assert n0.fails == 1 and n0.cool_until > time.monotonic()
            assert f.calls[0].endswith(":9000") and not f.calls[-1].endswith(":9000")
        finally:
            npl.REQUEST_TIMEOUT = old
    _run(main())


def test_bounded_retries_then_error():
    async def main():
        npl._pool = _pool(5)
        bili._probe_started = True

        class Blocked(Exception):
            status = 412

        async def behaviour(proxy):
            raise Blocked("412")
        f = _Fetcher(behaviour)
        try:
            await f._request_page("k", 1, "o")
            raise AssertionError("应该报错")
        except RuntimeError as exc:
            assert str(exc).startswith("BILI_API_BLOCKED")
        assert len(f.calls) == bili.NODE_TRIES
        assert sum(n.fails > 0 for n in npl._pool.nodes) == bili.NODE_TRIES
    _run(main())


def test_all_down_waits_for_proxy_and_alerts():
    async def main():
        pool = _pool(3)
        alerts = []
        pool._alert_down = lambda now: alerts.append(now)
        far = time.monotonic() + 600
        for n in pool.nodes:
            n.fails, n.cool_until = 3, far
        assert pool._pick(time.monotonic()) is None and alerts
    _run(main())


def test_no_proxy_never_connects_directly():
    with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, ANIHEAT_BILI_DIRECT="1"):
        assert not npl.load_nodes(os.path.join(directory, "missing.json"))
    for nodes in ([], [npl.Node("无代理", "")]):
        with pytest.raises(RuntimeError, match="无可用 B 站代理"):
            _run(npl.NodePool(nodes).acquire())


def test_queued_call_fails_if_all_exits_disappear():
    async def main():
        pool = _pool(1)
        pool.nodes[0].inflight = npl.NODE_MAX_INFLIGHT
        waiter = asyncio.create_task(pool.acquire())
        await asyncio.sleep(0)
        assert not waiter.done()

        async def offline(node):
            return None

        await pool.refresh_exits(offline)
        with pytest.raises(RuntimeError, match="无可用 B 站代理"):
            await asyncio.wait_for(waiter, 1)
    _run(main())


def test_bili_clients_refuse_unrouted_calls():
    from backend.heat.client import BiliSearchClient
    from anidb.ingest.characters import tag_info
    with pytest.raises(RuntimeError, match="缺少代理"):
        _run(bili.RoutedAioHTTPClient.request(None))
    with pytest.raises(RuntimeError, match="缺少代理"):
        _run(BiliSearchClient().get_json("https://invalid.test", {}))
    with pytest.raises(ValueError, match="代理"):
        tag_info("测试", proxy="")


def test_tag_lookup_uses_only_the_selected_node():
    from anidb.ingest.characters import tag_info
    proxy = "http://127.0.0.1:9876"
    with patch("anidb.ingest.characters.requests.Session") as factory:
        session = factory.return_value.__enter__.return_value
        session.get.return_value.json.return_value = {"data": {"tag_id": 11}}
        assert tag_info("测试", proxy=proxy) == {"tag_id": 11}
        assert session.trust_env is False
        assert session.get.call_args.kwargs["proxies"] == {"http": proxy, "https": proxy}
        assert not session.get.call_args.kwargs["allow_redirects"]


def test_backoff_and_half_open_revival():
    pool = _pool(1)
    n = pool.nodes[0]
    for expect in (30, 60, 120):
        n.inflight += 1
        pool.release(n, False, "timeout")
        assert round(n.cool_until - time.monotonic()) == expect
    n.cool_until = time.monotonic() - 1      # 冷却到期：半开，只放一个
    assert n.half_open(time.monotonic()) and n.free(time.monotonic())

    async def main():
        async def probe(node):
            return True
        npl.PROBE_INTERVAL, saved = 0.01, npl.PROBE_INTERVAL
        async def echo(node):
            return "9.9.9.9"
        task = asyncio.create_task(pool.probe_loop(probe, echo))
        await asyncio.sleep(0.1)
        task.cancel()
        npl.PROBE_INTERVAL = saved
        assert n.fails == 0 and n.cool_until == 0
    _run(main())


def test_hot_reload_keeps_state_and_drops_removed():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "nodes.json")
        json.dump({"nodes": [{"name": "a", "port": 1}, {"name": "b", "port": 2}]}, open(path, "w"))
        pool = npl.NodePool(path=path)
        a = pool.nodes[0]
        a.ok = 7
        time.sleep(0.01)
        json.dump({"color": "green", "nodes": [{"name": "a", "port": 8501}, {"name": "c", "port": 3}]}, open(path, "w"))
        os.utime(path, (time.time() + 5, time.time() + 5))
        assert pool.maybe_reload(force=True)
        names = [n.name for n in pool.nodes]
        assert names == ["a", "c"] and pool.nodes[0] is a and a.ok == 7
        assert a.proxy.endswith(":8501")   # 蓝绿切换：同名节点换到新端口、状态保留
        json.dump({"nodes": []}, open(path, "w"))
        os.utime(path, (time.time() + 9, time.time() + 9))
        assert not pool.maybe_reload(force=True)   # 坏表 / 空表：保留旧的
        assert [n.name for n in pool.nodes] == names


def test_same_exit_ip_shares_bucket():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "nodes.json")
        json.dump({"nodes": [{"name": "a", "port": 1, "exit": "x"}, {"name": "b", "port": 2, "exit": "x"},
                             {"name": "c", "port": 3, "enabled": False}]}, open(path, "w"))
        ns = npl.load_nodes(path)
        assert [n.name for n in ns] == ["a", "b"] and ns[0].bucket is ns[1].bucket


def test_local_proxy_refused_is_not_node_failure():
    """本机代理暂停期间等待，恢复后仍通过代理重试。"""
    async def main():
        npl._pool = _pool(3)
        bili._probe_started = True

        async def behaviour(proxy):
            if len(f.calls) == 1:
                raise ConnectionRefusedError(111, "Connect call failed ('127.0.0.1', 9000)")
            return [{"x": 1}], "videos"
        f = _Fetcher(behaviour)
        res = await asyncio.wait_for(f._request_page("k", 1, "o"), 5)
        assert res[1] == "videos" and len(f.calls) == 2 and all(f.calls)
        assert all(n.fails == 0 for n in npl._pool.nodes)
        assert not npl._pool.proxy_paused(time.monotonic())
    with patch.object(npl, "OUTAGE_PAUSE", 0.05):
        _run(main())


def test_identity_per_node_persisted():
    """每个节点一份 buvid（经自己的代理要），按节点名存盘；重新加载后同名节点沿用。"""
    import importlib
    import bilibili_api.utils.network as net
    with tempfile.TemporaryDirectory() as d:
        b = importlib.reload(bili)
        b.IDENT_PATH = os.path.join(d, "identities.json")
        seen = []

        async def spi():
            seen.append(npl.current_proxy.get())
            return {"b_3": f"B3-{len(seen)}", "b_4": f"B4-{len(seen)}"}

        async def active(b3, b4):
            return {}
        net._get_spi_buvid, net._active_buvid = spi, active
        n1, n2 = npl.Node("n1", "http://127.0.0.1:1"), npl.Node("n2", "http://127.0.0.1:2")

        async def main():
            a, c = await asyncio.gather(b.node_identity(n1), b.node_identity(n2))
            again = await b.node_identity(n1)
            return a, c, again
        a, c, again = _run(main())
        assert a["buvid3"] != c["buvid3"] and again["buvid3"] == a["buvid3"]
        assert sorted(seen) == ["http://127.0.0.1:1", "http://127.0.0.1:2"]
        if os.name != "nt":
            assert oct(os.stat(b.IDENT_PATH).st_mode & 0o777) == "0o600"
        b._idents, b._idents_mtime = {}, None   # 模拟重启
        assert _run(b.node_identity(n2))["buvid3"] == c["buvid3"] and len(seen) == 2
    importlib.reload(bili)
    bili.node_identity = _fake_identity


def _packet_setup(n, swap_delay=0.05):
    npl._pool = _pool(n)
    bili._probe_started = True
    swapped = []

    async def swap(node):
        await asyncio.sleep(swap_delay)
        swapped.append(node.name)
        return True
    bili._swap_identity = swap
    return swapped


def test_packet_rotates_node_and_reassigns_once():
    """空包：这个节点马上停用并后台换身份，这一页改派给别的节点一次。"""
    async def main():
        swapped = _packet_setup(3)

        async def behaviour(proxy):
            return ([], "packet") if proxy.endswith(":9000") else ([{"x": 1}], "videos")
        f = _Fetcher(behaviour)
        for n in npl._pool.nodes[1:]:
            n.inflight = 1     # 让 n0 先被选中
        n0 = npl._pool.nodes[0]

        async def free_others():
            await asyncio.sleep(0.01)
            for n in npl._pool.nodes[1:]:
                n.inflight = 0
            npl._pool._pump()
        asyncio.get_running_loop().create_task(free_others())
        res = await asyncio.wait_for(f._request_page("k", 1, "o"), 5)
        assert res[1] == "videos" and len(f.calls) == 2 and f.calls[0].endswith(":9000")
        assert n0.rotating and not n0.free(time.monotonic())   # 换好之前不分请求
        await asyncio.sleep(0.1)
        assert swapped == ["n0"] and not n0.rotating and n0.fails == 0
    _run(main())


def test_second_packet_aborts_page():
    """改派的节点也空包：不再改派，交给空包处理（中止）。"""
    async def main():
        swapped = _packet_setup(4)

        async def behaviour(proxy):
            return [], "packet"
        f = _Fetcher(behaviour)
        res = await asyncio.wait_for(f._request_page("k", 1, "o"), 5)
        assert res[1] == "packet" and len(f.calls) == 2
        assert sum(n.rotating for n in npl._pool.nodes) == 2
        await asyncio.sleep(0.1)
        assert len(swapped) == 2
    _run(main())


def test_packet_with_no_other_node_aborts_at_once():
    async def main():
        _packet_setup(1)

        async def behaviour(proxy):
            return [], "packet"
        f = _Fetcher(behaviour)
        res = await asyncio.wait_for(f._request_page("k", 1, "o"), 5)
        assert res[1] == "packet" and len(f.calls) == 1
    _run(main())


def test_identity_file_merge_hot_reload_and_rotation():
    """写身份先合并盘上内容（手工改的不丢）；文件变了内存跟着变；定期换只换到期且空闲的节点，失败保留旧的。"""
    import importlib
    with tempfile.TemporaryDirectory() as d:
        b = importlib.reload(bili)
        b.IDENT_PATH = os.path.join(d, "identities.json")
        now = time.time()
        old = int(now - npl.IDENT_MAX_AGE * 2)
        with open(b.IDENT_PATH, "w") as f:
            json.dump({"a": {"buvid3": "A", "buvid4": "A", "ua": "u", "created": old},
                       "b": {"buvid3": "B", "buvid4": "B", "ua": "u", "created": old},
                       "c": {"buvid3": "C", "buvid4": "C", "ua": "u", "created": int(now)}}, f)
        assert b._load_idents()["a"]["buvid3"] == "A"
        # 手工改 a（模拟今天的英国03），进程里写 c：a 的手工值不能被冲掉
        time.sleep(0.01)
        with open(b.IDENT_PATH) as f:
            disk = json.load(f)
        disk["a"]["buvid3"] = "A-manual"
        with open(b.IDENT_PATH, "w") as f:
            json.dump(disk, f)
        assert b._load_idents()["a"]["buvid3"] == "A-manual"   # 热加载
        b._write_ident("c", {"buvid3": "C2", "buvid4": "C2", "ua": "u", "created": int(now)})
        with open(b.IDENT_PATH) as f:
            disk = json.load(f)
        assert disk["a"]["buvid3"] == "A-manual" and disk["c"]["buvid3"] == "C2"
        if os.name != "nt":
            assert oct(os.stat(b.IDENT_PATH).st_mode & 0o777) == "0o600"

        npl._pool = npl.NodePool([npl.Node(x, f"http://127.0.0.1:{i}") for i, x in enumerate("abc")])
        na, nb, nc = npl._pool.nodes
        na.bucket.inflight = 1          # a 有在途请求：不动它
        nc.bucket.inflight = 1          # c 刚建、槽位可能就在半小时内：让它一直忙，测试不受当前时刻影响
        fail = {"v": True}

        async def activate(node):
            if fail["v"]:
                raise OSError("down")
            # 换好的身份创建时间放在测试里各个“现在”之后，下一个槽位一定晚于测试用到的时刻
            return {"buvid3": node.name + "-new", "buvid4": "x", "ua": "u", "created": int(now + npl.IDENT_RETRY_SEC + 10)}
        b._activate = activate

        async def main():
            assert await b.rotate_once(now) is None            # b 到期但激活失败：保留旧的
            assert b._load_idents()["b"]["buvid3"] == "B"
            assert await b.rotate_once(now + 1) is None        # 失败后 IDENT_RETRY_SEC 内不再试
            fail["v"] = False
            assert await b.rotate_once(now + npl.IDENT_RETRY_SEC + 1) == "b"
            assert await b.rotate_once(now + npl.IDENT_RETRY_SEC + 2) is None   # 每轮一个；a、c 在忙
            na.bucket.inflight = 0
            assert await b.rotate_once(now + npl.IDENT_RETRY_SEC + 3) == "a"
        _run(main())
        assert b._load_idents()["b"]["buvid3"] == "b-new" and b._load_idents()["c"]["buvid3"] == "C2"
        # 没有 created：启动后错开到期，不在第一分钟
        assert b._START + 60 <= b._ident_due("x", {"buvid3": "1"}) <= b._START + npl.IDENT_STAGGER_SEC
        # 同一时刻一起换过的 N 个节点：下一次到期在窗口里均匀错开，间隔 IDENT_MAX_AGE/N；之后每个正好隔 IDENT_MAX_AGE
        names = [f"node{i}" for i in range(8)]
        t0 = 1_800_000_000.0
        dues = sorted(b._ident_due(x, {"created": t0}, names) for x in names)
        assert t0 < dues[0] and dues[-1] <= t0 + npl.IDENT_MAX_AGE
        gaps = [y - x for x, y in zip(dues, dues[1:])]
        assert all(abs(g - npl.IDENT_MAX_AGE / 8) < 1e-6 for g in gaps)
        d0 = b._ident_due("node3", {"created": t0}, names)
        assert b._ident_due("node3", {"created": d0 + 5}, names) == d0 + npl.IDENT_MAX_AGE   # 换完排到自己下一个槽位
    importlib.reload(bili)
    bili.node_identity = _fake_identity


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
