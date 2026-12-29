from __future__ import annotations

import asyncio
from dataclasses import replace

import aiohttp

from backend.version import USER_AGENT
from backend.lib import node_pool

from .models import SearchOutcome, SearchResult


def _page_number(data, field):
    value = str(data.get(field)) if isinstance(data, dict) else ""
    return int(value) if value.isdecimal() and len(value) <= 9 else None


class BiliSearchClient:
    def __init__(self, proxy: str | None = None):
        self.proxy = proxy
        self._closed = False
        self._used_search = False
        self._pending: dict[tuple, asyncio.Task[SearchResult]] = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.close()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        tasks = list(self._pending.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._pending.clear()
        if self._used_search:
            from backend.lib import bili

            # 搜索走共享传输层，只在 CLI / 服务退出、请求已回收后释放。
            await bili.close_sessions()

    async def search_videos(self, keyword: str, *, page: int = 1, order: str = "click",
                            begin_s: int, end_s: int, priority: int = node_pool.PRIO_OTHER) -> SearchResult:
        key = (keyword, page, order, begin_s, end_s)
        if self._closed:
            raise RuntimeError("搜索客户端已关闭")
        if key not in self._pending:
            task = asyncio.create_task(self._page(key, priority))
            self._pending[key] = task

            def cleanup(done):
                self._pending.pop(key, None)
                if not done.cancelled():
                    done.exception()

            task.add_done_callback(cleanup)
        return await asyncio.shield(self._pending[key])

    async def _page(self, key: tuple, priority: int) -> SearchResult:
        from backend.lib import bili

        keyword, page, order, begin, end = key
        params = dict(keyword=keyword, page=page, order=order, search_type="video",
                      page_size=42, duration=0, tids=bili.zone_tid(), pubtime_begin_s=begin,
                      pubtime_end_s=end)
        result = await self._request(params, priority)
        # The shared task owns the retry. Keep the original query, cutoff and priority.
        if result.outcome != SearchOutcome.ERROR or result.reason not in ("timeout", "offline", "local_proxy"):
            return result
        await asyncio.sleep(0.5)
        return replace(await self._request(params, priority), retry_reason=result.reason)

    async def _request(self, params: dict, priority: int) -> SearchResult:
        from backend.lib import bili

        if self._closed:
            raise RuntimeError("搜索客户端已关闭")
        self._used_search = True
        pool = node_pool.pool()
        node = await pool.acquire(priority)
        token = node_pool.current_proxy.set(node.proxy)
        identity = None
        ok, count, error = True, False, ""
        try:
            async with asyncio.timeout(node_pool.REQUEST_TIMEOUT):
                identity = bili.current_ident.set(await bili.node_identity(node))
                data = await bili.bili_search_api(params)
            kind = bili.classify_search_response(data, params["page"])
            pages = _page_number(data, "numPages")
            if params["search_type"] == "video":
                returned = _page_number(data, "page")
                wrong_page = kind == "videos" and returned is not None and returned != params["page"]
                contradictory = kind == "past_last" and pages == 0 and _page_number(data, "numResults")
                if wrong_page or contradictory:
                    return SearchResult(SearchOutcome.ERROR, [], pages, "分页信息矛盾", reason="invalid_page")
            count = True
            if kind == "videos":
                rows = data if isinstance(data, list) else data["result"]
                videos = [v for v in rows if isinstance(v, dict)]
                if params["search_type"] == "video":
                    enriched = []
                    for video in videos:
                        try:
                            item = bili.enrich_video(video)
                        except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
                            continue
                        if isinstance(item, dict) and isinstance(item.get("bvid"), str) and item["bvid"].strip():
                            enriched.append(item)
                    videos = enriched
                    # Do not shorten a mixed page: its length also controls pagination.
                    if not any(v.get("title") and v.get("pubdate") and v.get("play") is not None for v in videos):
                        videos = []
                if not videos:
                    count = False
                    return SearchResult(SearchOutcome.ERROR, [], pages, "无有效搜索记录", reason="invalid_rows")
                return SearchResult(SearchOutcome.VIDEOS, videos, pages)
            if kind in ("no_result", "past_last"):
                return SearchResult(SearchOutcome.EMPTY, [], pages)
            ok, error = False, kind
            bili.rotate_after_packet(node)
            return SearchResult(SearchOutcome.PACKET, [], pages, kind, reason=kind)
        except Exception as exc:
            kind = bili.search_error_kind(exc)
            if getattr(exc, "status", None) is not None and kind in ("timeout", "offline"):
                # An HTTP response can mention a timeout without being a transport failure.
                kind = "api"
            elif node.proxy and bili._local_proxy_refused(exc):
                pool.local_outage()
                kind = "local_proxy"
            # Transport exceptions may include a proxy URL or credentials.
            error = kind
            ok = kind == "csrf"
            count = kind in ("blocked", "timeout", "offline")
            outcome = SearchOutcome.BANNED if ok else SearchOutcome.ERROR
            return SearchResult(outcome, [], error=error, reason=kind)
        finally:
            if identity is not None:
                bili.current_ident.reset(identity)
            node_pool.current_proxy.reset(token)
            pool.release(node, ok, error, count=count)

    async def search_bangumi_media(self, keyword: str, *, is_movie: bool = False) -> list[dict]:
        params = dict(keyword=keyword, search_type="media_ft" if is_movie else "media_bangumi", page=1)
        result = await self._request(params, node_pool.PRIO_OTHER)
        if result.outcome in (SearchOutcome.PACKET, SearchOutcome.ERROR):
            raise RuntimeError(result.error)
        return result.videos

    async def get_json(self, url: str, params: dict):
        if self._closed:
            raise RuntimeError("搜索客户端已关闭")
        proxy = self.proxy or node_pool.current_proxy.get()
        if not proxy:
            raise RuntimeError("B 站请求缺少代理")
        timeout = aiohttp.ClientTimeout(total=node_pool.REQUEST_TIMEOUT)
        headers = {"User-Agent": USER_AGENT, "Referer": "https://www.bilibili.com/"}
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.get(url, params=params, proxy=proxy) as response:
                response.raise_for_status()
                return await response.json(content_type=None)
