from __future__ import annotations

import asyncio
import inspect

import aiohttp

from backend.lib import node_pool

from .models import SearchOutcome, SearchResult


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
            for owner in (bili, node_pool):
                close = getattr(owner, "close_sessions", None) or getattr(owner, "close_session", None)
                if callable(close):
                    result = close()
                    if inspect.isawaitable(result):
                        await result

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
        return await self._request(params, priority)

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
            raw_pages = data.get("numPages") if isinstance(data, dict) else None
            pages = int(raw_pages) if str(raw_pages).isdecimal() and len(str(raw_pages)) <= 9 else None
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
                        if isinstance(item, dict) and item.get("bvid"):
                            enriched.append(item)
                    videos = enriched
                if not videos:
                    return SearchResult(SearchOutcome.ERROR, [], pages, "无有效搜索记录")
                return SearchResult(SearchOutcome.VIDEOS, videos, pages)
            if kind in ("no_result", "past_last"):
                return SearchResult(SearchOutcome.EMPTY, [], pages)
            ok, error = False, kind
            bili.rotate_after_packet(node)
            return SearchResult(SearchOutcome.PACKET, [], pages, kind)
        except Exception as exc:
            kind = bili.search_error_kind(exc)
            error = f"{kind}: {exc}"
            ok = kind == "csrf"
            count = kind in ("blocked", "timeout", "offline")
            outcome = SearchOutcome.BANNED if ok else SearchOutcome.ERROR
            return SearchResult(outcome, [], error=error)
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
        timeout = aiohttp.ClientTimeout(total=node_pool.REQUEST_TIMEOUT)
        headers = {"User-Agent": "Aniheat/2.0", "Referer": "https://www.bilibili.com/"}
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.get(url, params=params, proxy=self.proxy) as response:
                response.raise_for_status()
                return await response.json(content_type=None)

    async def fetch_tag_use_count(self, tag_name: str) -> int:
        data = await self.get_json("https://api.bilibili.com/x/tag/info", {"tag_name": tag_name})
        info = data.get("data") or {}
        count = info.get("count")
        uses = count.get("use") if isinstance(count, dict) else count
        return max(0, int(uses or info.get("use") or 0))

    async def fetch_suggest(self, term: str) -> list[str]:
        data = await self.get_json("https://s.search.bilibili.com/main/suggest",
                                   {"term": term, "main_ver": "v1", "func": "suggest", "suggest_type": "accurate"})
        result = data.get("result") or data.get("data") or []
        if isinstance(result, dict):
            result = result.get("tag") or []
        return [s if isinstance(s, str) else s.get("value") or s.get("name") or ""
                for s in result if isinstance(s, (str, dict))]
