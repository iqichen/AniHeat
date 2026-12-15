"""服务运行时小件：后台事件循环（aioloop）、按 key 的锁（locks）、/api 限流（ratelimit）。
"""
from __future__ import annotations


# ===== aioloop：排行和单番热度查询共用的 asyncio 事件循环（一个后台线程）。B站限速器挂在这个循环上，所以两边共用限速。
import asyncio
import threading

loop = asyncio.new_event_loop()


def _loop_thread() -> None:
    asyncio.set_event_loop(loop)
    loop.run_forever()


threading.Thread(target=_loop_thread, name="rank-loop", daemon=True).start()


# ===== locks：按键分的锁：同一季的目录读写排队，不同季互不阻塞。
import threading


class KeyedLocks:
    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._locks: dict[object, threading.Lock] = {}

    def __call__(self, key) -> threading.Lock:
        with self._mu:
            lock = self._locks.get(key)
            if lock is None:
                lock = self._locks[key] = threading.Lock()
            return lock


# ===== ratelimit：防爬虫：按真实 IP 限速。静态文件不限。
import threading
import time

from backend.lib import config

# 页面加载固定会打的接口。
_PAGE = {
    "/api/meta", "/api/status", "/api/board", "/api/poster", "/api/visits",
    "/api/event", "/api/curve/list", "/api/talk/me",
}

_mu = threading.Lock()
_buckets: dict[tuple[str, str], tuple[float, float]] = {}  # (ip, 桶) -> (令牌, 上次时间)
_last_sweep = 0.0


def allow(ip: str, path: str, now: float | None = None) -> bool:
    """这次请求放不放行。"""
    if path in _PAGE:
        return True
    if path == "/api/heat":
        return _take(ip, "heat", config.API_HEAT_BURST, config.API_HEAT_INTERVAL, now)
    return _take(ip, "crawl", config.API_CRAWL_BURST, config.API_CRAWL_INTERVAL, now)


def _take(ip: str, kind: str, burst: int, interval: float, now: float | None) -> bool:
    global _last_sweep
    now = time.monotonic() if now is None else now
    rate = 1.0 / interval
    cap = float(burst)
    with _mu:
        tokens, last = _buckets.get((ip, kind), (cap, now))
        tokens = min(cap, tokens + (now - last) * rate)
        ok = tokens >= 1.0
        if ok:
            tokens -= 1.0
        _buckets[(ip, kind)] = (tokens, now)
        if now - _last_sweep > 300:
            _last_sweep = now
            for key, (_t, seen) in list(_buckets.items()):
                if now - seen > 120:
                    del _buckets[key]
    return ok
