from __future__ import annotations

import argparse
import asyncio
import inspect
import re
from collections import Counter
from dataclasses import replace
from datetime import date, timedelta
from html import unescape
from types import SimpleNamespace

from backend.db_v2.v2_schema import season_key
from backend.lib import timeutil

from .character import CharacterHeatEngine
from .client import BiliSearchClient
from .models import AnimeTarget, BoardResult, SearchOutcome, SearchResult, VideoRecord
from .scoring import (
    ALGORITHM_VERSION, SEASONAL_HALF_DAYS, WEEKLY_HALF_DAYS,
    compute_video_relevance, normalize, score_season_pool, video_tags,
)
from .store import HeatStore


class SearchUnavailable(RuntimeError):
    """所有有效搜索均失败，不能将本次结果记作零热度。"""


def _record(raw: dict, target: AnimeTarget, groups: list[list[str]]) -> VideoRecord | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("bvid"), str) or not raw["bvid"]:
        return None
    if not isinstance(raw.get("title", ""), str):
        return None
    coef, split = compute_video_relevance(raw, target, groups)
    if coef < 0.5:
        return None

    def number(*names: str) -> int:
        for name in names:
            if raw.get(name) is not None:
                try:
                    return min(2**63 - 1, max(0, int(raw[name])))
                except (ValueError, TypeError, OverflowError):
                    continue
        return 0

    return VideoRecord(raw["bvid"], number("mid"), str(raw.get("author") or ""),
                       unescape(re.sub("<[^>]+>", "", raw.get("title") or "")), tuple(video_tags(raw)),
                       number("pubdate"), number("play"), number("like", "likes"),
                       number("favorites", "favorite"), number("danmaku", "video_review"),
                       number("reply", "review"), str(raw.get("duration") or "1:0"), coef, split)


def _window(target: AnimeTarget, start: date, eval_ts: int, history: bool,
            dates: list[str]) -> tuple[int, int]:
    from backend.lib import bili

    try:
        first = date.fromisoformat(target.start_date[:10]) if target.start_date else start
    except ValueError:
        first = start
    context = SimpleNamespace(history=history, now=eval_ts)
    begin, end = bili.anime_search_window(first.isoformat(), context)
    if history:
        nxt = next((d for d in dates if d > first.isoformat()), None)
        if nxt:
            days = max(bili.PAST_WINDOW_MIN_DAYS, min(bili.PAST_WINDOW_MAX_DAYS,
                       (date.fromisoformat(nxt) - first).days))
            end = min(end, int(timeutil.day_end(first + timedelta(days=days - 1)).timestamp()))
    return max(begin, int(timeutil.day_start(start).timestamp())), min(end, eval_ts)


class HeatEngine:
    def __init__(self, store: HeatStore | None = None, client: BiliSearchClient | None = None,
                 *, concurrency: int = 6, db_path=None, index_db=None):
        self.store = store or HeatStore(db_path=db_path, index_db=index_db)
        self.client = client or BiliSearchClient()
        self.concurrency = max(1, concurrency)

    async def _collect(self, targets: list[AnimeTarget], windows: dict[int, tuple[int, int]],
                       half_days: float, eval_ts: int, deep_count: int, weekly: bool,
                       progress_cb=None, strict: bool = False):
        groups = [list(t.search_terms) for t in targets]
        pool: dict[int, dict[str, VideoRecord]] = {t.anime_id: {} for t in targets}
        winners: dict[int, tuple[str, SearchResult]] = {}
        outcomes = Counter()
        sem = asyncio.Semaphore(self.concurrency)

        async def page(t: AnimeTarget, term: str, order: str, n: int) -> tuple[SearchResult, int]:
            begin, end = windows[t.anime_id]
            try:
                async with sem:
                    result = await self.client.search_videos(term, page=n, order=order, begin_s=begin, end_s=end)
            except Exception as exc:
                result = SearchResult(SearchOutcome.ERROR, [], error=str(exc))
            outcomes[result.outcome.value] += 1
            if result.outcome != SearchOutcome.VIDEOS:
                return result, 0
            plays = 0
            seen = set()
            for raw in result.videos:
                video = _record(raw, t, groups)
                if video and begin <= video.pubdate <= end and video.bvid not in seen:
                    seen.add(video.bvid)
                    pool[t.anime_id][video.bvid] = video
                    plays += video.play
            return result, plays

        async def screen(t: AnimeTarget):
            best = -1
            for term in t.search_terms:
                result, plays = await page(t, term, "click", 1)
                if result.outcome == SearchOutcome.EMPTY:
                    plays = -1
                elif result.outcome != SearchOutcome.VIDEOS:
                    continue
                if t.anime_id not in winners or plays > best:
                    winners[t.anime_id] = term, result
                    best = plays

        async def deepen(t: AnimeTarget):
            term, first = winners[t.anime_id]
            for order, pages in (("click", range(2, 4)), ("totalrank", range(1, 3))):
                prev = first if order == "click" else None
                for n in pages:
                    if prev and (len(prev.videos) < 35 or (prev.num_pages is not None and n > prev.num_pages)):
                        break
                    prev, _ = await page(t, term, order, n)
            if weekly:
                await page(t, term, "pubdate", 1)

        async def stage(name, batch, work):
            done = 0

            async def run(t):
                nonlocal done
                await work(t)
                done += 1
                if progress_cb:
                    value = progress_cb(name, done, len(batch))
                    if inspect.isawaitable(value):
                        await value

            async with asyncio.TaskGroup() as group:
                for target in batch:
                    group.create_task(run(target))

        def score():
            valid = [t for t in targets if t.anime_id in winners]
            return score_season_pool(valid, {k: list(v.values()) for k, v in pool.items()},
                                     half_days=half_days, eval_ts=eval_ts)

        def reject_incomplete(reason):
            error = SearchUnavailable if outcomes["packet"] or outcomes["error"] else RuntimeError
            raise error(f"{reason}，拒绝写入零热度 {dict(outcomes)}")

        if not any(t.search_terms for t in targets):
            raise ValueError("没有可用搜索词")
        await stage("screen", targets, screen)
        if not winners:
            reject_incomplete("BILI_NO_VALID_PAGE 无有效首屏")
        rough, _ = score()
        selected = {e.anime_id for e in rough[:max(0, deep_count)]}
        deep = [t for t in targets if t.anime_id in selected]
        await stage("deep", deep, deepen)
        videos = {v.bvid: v for items in pool.values() for v in items.values()}
        entries, baseline = score()
        if strict and not any(e.video_count for e in entries) and any(
                outcomes[k.value] for k in (SearchOutcome.ERROR, SearchOutcome.PACKET, SearchOutcome.BANNED)):
            reject_incomplete("BILI_INCOMPLETE 搜索不完整")
        stats = dict(targets=len(targets), deep=len(deep), videos=len(videos),
                     outcomes=dict(outcomes), missing_first_pages=len(targets) - len(winners))
        return entries, baseline, stats, list(videos.values())

    async def run_season(self, season: str, *, period_type: str = "seasonal", deep_count: int = 25,
                         publish: bool = True, progress_cb=None) -> BoardResult:
        season = season_key(season)
        if period_type not in ("seasonal", "weekly") or not re.fullmatch(r"\d{4}-(01|04|07|10)", season):
            raise ValueError((season, period_type))
        targets = self.store.load_season_targets(season)
        if not targets:
            raise ValueError(f"{season} 没有番剧")
        start = date.fromisoformat(season + "-01")
        next_start = date(start.year + 1, 1, 1) if start.month == 10 else start.replace(month=start.month + 3)
        now = int(timeutil.ts())
        history = timeutil.from_ts(now).date() >= next_start
        if now < timeutil.day_start(start).timestamp():
            raise ValueError(f"{season} 尚未开始")
        # next_start 是季末次日，向后六天的日末即季末 + 7 天。
        eval_ts = now
        if history:
            eval_ts = min(now, int(timeutil.day_end(next_start + timedelta(days=6)).timestamp()))
        dates = {ip: self.store.ip_dates(ip) for ip in {t.ip_id for t in targets}} if history else {}
        windows = {t.anime_id: _window(t, start, eval_ts, history, dates.get(t.ip_id, [])) for t in targets}
        skipped = [t.anime_id for t in targets if windows[t.anime_id][0] >= windows[t.anime_id][1]]
        targets = [t for t in targets if windows[t.anime_id][0] < windows[t.anime_id][1]]
        if not targets:
            raise ValueError(f"{season} 暂无有效搜索窗口")
        weekly = period_type == "weekly"
        half = WEEKLY_HALF_DAYS if weekly else SEASONAL_HALF_DAYS
        entries, baseline, stats, videos = await self._collect(
            targets, windows, half, eval_ts, deep_count, weekly, progress_cb)
        stats["skipped_windows"] = skipped
        self.store.upsert_videos(videos, season)
        result = BoardResult(season, period_type, timeutil.iso(timeutil.from_ts(eval_ts)), half,
                             ALGORITHM_VERSION, entries, baseline, stats)
        characters = CharacterHeatEngine(self.store.db_path)
        males, females = characters.score_season(season, half_days=half, eval_ts=eval_ts)
        if publish:
            self.store.publish_board(result, males=males, females=females)
            if period_type == "seasonal":
                characters.sync_appearances_from_heat(males, females, min_ups=5, top_n=30)
        return result

    async def compute_ip_heat(self, target_id: str | int, *, save: bool = True) -> dict:
        target = self.store.load_ip_target(target_id)
        if not target:
            raise LookupError(f"未找到作品 {target_id}")
        dates = self.store.ip_dates(target.ip_id)
        if not dates:
            raise ValueError(f"{target.ip_id} 没有首播日")
        begin = int(timeutil.day_start(date.fromisoformat(dates[0])).timestamp())
        now = int(timeutil.ts())
        if begin > now:
            raise ValueError(f"{target.ip_id} 尚未首播")
        first = target
        if target_id != target.ip_id:
            first = self.store.load_ip_target(target.ip_id) or target
        denied = {normalize(term) for term in self.store.denied_terms(first.ip_id, first.anime_id)}
        terms = tuple(dict.fromkeys(term for term in (first.ip_name, *first.search_terms)
                                    if normalize(term) not in denied))
        target = replace(first, search_terms=tuple(filter(None, terms)), is_franchise_movie=False,
                         movie_signals=())
        entries, _, stats, videos = await self._collect(
            [target], {target.anime_id: (begin, now)}, SEASONAL_HALF_DAYS, now, 1, False, strict=True)
        entry = entries[0]
        heat = round(entry.score)
        quality = "measured" if entry.video_count else "confirmed_empty"
        if save:
            self.store.upsert_videos(videos, target.season)
            self.store.append_ip_heat(target.ip_id, heat, quality=quality)
        return dict(ip_id=target.ip_id, heat=heat, bili_heat=heat, quality=quality,
                    video_count=entry.video_count, up_count=entry.up_count, stats=stats)

    async def close(self) -> None:
        await self.client.close()


async def _main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db-path")
    parser.add_argument("--season", required=True)
    parser.add_argument("--period", choices=["seasonal", "weekly"], default="seasonal")
    parser.add_argument("--no-publish", action="store_true")
    parser.add_argument("--concurrency", type=int, default=6)
    args = parser.parse_args()
    async with BiliSearchClient() as client:
        result = await HeatEngine(client=client, db_path=args.db_path, concurrency=args.concurrency).run_season(
            args.season, period_type=args.period, publish=not args.no_publish)
    print(result.season, result.period_type, result.as_of, result.stats)
    for entry in result.entries:
        print(entry.rank, entry.title, round(entry.score))


if __name__ == "__main__":
    asyncio.run(_main())
