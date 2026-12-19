from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import re
from collections import Counter
from dataclasses import asdict, replace
from datetime import date, timedelta
from html import unescape
from pathlib import Path

from backend.db_v2.v2_schema import season_key
from backend.lib import timeutil
from backend.lib.db import CACHE_DIR

from .character import CharacterHeatEngine, VideoIndex
from .client import BiliSearchClient
from .models import AnimeTarget, BoardResult, SearchOutcome, SearchResult, VideoRecord
from .scoring import (
    ALGORITHM_VERSION, HEAT_SCALE, SEASONAL_HALF_DAYS, WEEKLY_HALF_DAYS,
    compute_video_relevance, normalize, score_season_pool, valid_duration, video_tags,
)
from .store import HeatStore


class SearchUnavailable(RuntimeError):
    """所有有效搜索均失败，不能将本次结果记作零热度。"""


def _record(raw: dict) -> VideoRecord | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("bvid"), str) or not raw["bvid"]:
        return None
    if not isinstance(raw.get("title", ""), str):
        return None
    duration = str(raw.get("duration", ""))
    if not valid_duration(duration):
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
                       number("reply", "review"), duration)


def _begin(start: date) -> int:
    return int(timeutil.day_start(start - timedelta(days=30)).timestamp())


def _window(target: AnimeTarget, start: date, eval_ts: int) -> tuple[int, int]:
    try:
        first = date.fromisoformat(target.start_date[:10]) if target.start_date else start
    except ValueError:
        first = start
    # A reviewed Bilibili discussion anchors the lead-in. Keep legacy windows elsewhere.
    return _begin(first if target.heat_basis == "bili_discussion" else min(first, start)), eval_ts


class HeatEngine:
    def __init__(self, store: HeatStore | None = None, client: BiliSearchClient | None = None,
                 *, concurrency: int = 6, db_path=None):
        self.store = store or HeatStore(db_path=db_path)
        self.client = client or BiliSearchClient()
        self.concurrency = max(1, concurrency)

    async def _search(self, sem, term, order, page, begin, end):
        try:
            async with sem:
                return await self.client.search_videos(term, page=page, order=order, begin_s=begin, end_s=end)
        except Exception as exc:
            return SearchResult(SearchOutcome.ERROR, [], error=str(exc))

    async def _collect(self, targets: list[AnimeTarget], windows: dict[int, tuple[int, int]],
                       half_days: float, eval_ts: int, deep_count: int, weekly: bool,
                       progress_cb=None, strict: bool = False):
        sensitive = [t for t in targets if t.is_sensitive]
        targets = [t for t in targets if not t.is_sensitive]
        long_keys = {k for t in targets for term in t.search_terms if len(k := normalize(term)) >= 3}
        videos: dict[str, VideoRecord] = {}
        matched: dict[int, dict[str, None]] = {t.anime_id: {} for t in targets}
        winners: dict[int, tuple[str, SearchResult]] = {}
        outcomes = Counter()
        sem = asyncio.Semaphore(self.concurrency)

        async def page(t: AnimeTarget, term: str, order: str, n: int) -> tuple[SearchResult, int]:
            begin, end = windows[t.anime_id]
            result = await self._search(sem, term, order, n, begin, end)
            outcomes[result.outcome.value] += 1
            if result.outcome != SearchOutcome.VIDEOS:
                return result, 0
            plays = 0
            seen = set()
            for raw in result.videos:
                video = _record(raw)
                if (video and begin <= video.pubdate <= end and video.bvid not in seen
                        and compute_video_relevance(video, t, long_keys)):
                    seen.add(video.bvid)
                    videos.setdefault(video.bvid, video)
                    matched[t.anime_id][video.bvid] = None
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

        async def fetch_recent(t: AnimeTarget):
            if t.search_terms:
                primary = t.search_terms[0]
                recent, _ = await page(t, primary, "pubdate", 1)
                if recent.outcome == SearchOutcome.VIDEOS and t.anime_id not in winners:
                    winners[t.anime_id] = primary, SearchResult(SearchOutcome.EMPTY, [])

        async def deepen(t: AnimeTarget):
            term, first = winners[t.anime_id]
            for order, pages in (("click", range(2, 4)), ("totalrank", range(1, 3))):
                prev = first if order == "click" else None
                for n in pages:
                    if prev and (len(prev.videos) < 35 or (prev.num_pages is not None and n > prev.num_pages)):
                        break
                    prev, _ = await page(t, term, order, n)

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
            pool = {aid: [videos[key] for key in keys] for aid, keys in matched.items()}
            return score_season_pool(valid + sensitive, pool, half_days=half_days, eval_ts=eval_ts)

        def reject_incomplete(reason):
            error = SearchUnavailable if outcomes["packet"] or outcomes["error"] else RuntimeError
            raise error(f"{reason}，拒绝写入零热度 {dict(outcomes)}")

        if targets and not any(t.search_terms for t in targets):
            raise ValueError("没有可用搜索词")
        await stage("screen", targets, screen)
        # Only click results should determine which targets get deep searches.
        rough, _ = score()
        selected = {e.anime_id for e in rough[:max(0, deep_count)]}
        deep = [t for t in targets if t.anime_id in selected]
        await stage("deep", deep, deepen)
        if weekly:
            await stage("pubdate", targets, fetch_recent)
        if targets and not winners:
            reject_incomplete("BILI_NO_VALID_PAGE 无有效首屏")
        entries, baseline = score()
        if strict and not any(e.video_count for e in entries) and any(
                outcomes[k.value] for k in (SearchOutcome.ERROR, SearchOutcome.PACKET, SearchOutcome.BANNED)):
            reject_incomplete("BILI_INCOMPLETE 搜索不完整")
        stats = dict(targets=len(targets), sensitive=len(sensitive), deep=len(deep), videos=len(videos),
                     outcomes=dict(outcomes), missing_first_pages=len(targets) - len(winners))
        return entries, baseline, stats, videos, {aid: list(matched[aid]) for aid in matched if aid in winners}

    async def _supplement(self, plan, videos, begin, end):
        sem = asyncio.Semaphore(self.concurrency)
        queries = dict.fromkeys(plan)
        results = await asyncio.gather(*(self._search(sem, *query, begin, end) for query in queries))
        for result in results:
            if result.outcome != SearchOutcome.VIDEOS:
                continue
            for raw in result.videos:
                video = _record(raw)
                if video and begin <= video.pubdate <= end:
                    videos.setdefault(video.bvid, video)
        return dict(Counter(r.outcome.value for r in results))

    async def run_season(self, season: str, *, period_type: str = "seasonal", deep_count: int = 20,
                         publish: bool = True, progress_cb=None, dump_cache: Path | None = None,
                         cutoff_ts: int | None = None) -> BoardResult:
        season = season_key(season)
        if period_type not in ("seasonal", "weekly") or not re.fullmatch(r"\d{4}-(01|04|07|10)", season):
            raise ValueError((season, period_type))
        targets = self.store.load_season_targets(season)
        if not targets:
            raise ValueError(f"{season} 没有番剧")
        start = date.fromisoformat(season + "-01")
        next_start = date(start.year + 1, 1, 1) if start.month == 10 else start.replace(month=start.month + 3)
        now = int(timeutil.ts())
        if cutoff_ts is not None:
            if period_type != "weekly" or cutoff_ts > now:
                raise ValueError("只能补跑已过去的周榜")
            now = cutoff_ts
        history = timeutil.from_ts(now).date() >= next_start
        if now < timeutil.day_start(start).timestamp():
            raise ValueError(f"{season} 尚未开始")
        # next_start 是季末次日，向后六天的日末即季末 + 7 天。
        eval_ts = now
        if history:
            eval_ts = min(now, int(timeutil.day_end(next_start + timedelta(days=6)).timestamp()))
        windows = {t.anime_id: _window(t, start, eval_ts) for t in targets if not t.is_sensitive}
        targets = [t for t in targets if t.is_sensitive or windows[t.anime_id][0] <= eval_ts]
        if not targets:
            raise ValueError(f"{season} 尚无进入热度窗口的作品")
        weekly = period_type == "weekly"
        half = WEEKLY_HALF_DAYS if weekly else SEASONAL_HALF_DAYS
        entries, baseline, stats, videos, matched = await self._collect(
            targets, windows, half, eval_ts, deep_count, weekly, progress_cb)
        roster = CharacterHeatEngine(self.store.db_path).load_season(season)
        anime_scores = {e.anime_id: e.score for e in entries}
        params = dict(half_days=half, eval_ts=eval_ts, baseline=baseline, anime_scores=anime_scores)
        index = VideoIndex(videos.values())
        begin = _begin(start)
        selected = []
        plan = []
        if windows and roster.queries:
            # 锁定原有补搜名单，简称不参与抢占名额。
            rough = roster.score(index, include_shorts=False, top_k_videos=0, **params)
            plan = roster.search_plan(rough, weekly, anime_scores=anime_scores, selected=selected)
            if plan:
                stats["character_outcomes"] = await self._supplement(plan, videos, begin, eval_ts)
                index.update(videos.values())

        # 反哺的 Top 30、UP 数、归属全部冻结在原补搜池，避免简称间接改变门槛。
        appearance_boards = ((), ())
        if publish and not weekly:
            appearance_boards = roster.score(index, include_shorts=False, drop_zero=True,
                                             top_k_videos=0, **params)

        # Skip only requests that already covered the full character window.
        searched = {(term, "click", 1) for t in targets if not t.is_sensitive and windows[t.anime_id][0] <= begin
                    for term in t.search_terms}
        extra = roster.short_plan(index, selected, searched.union(plan))
        stats["short_queries"] = len(extra)
        stats["short_outcomes"] = {}
        if extra:
            stats["short_outcomes"] = await self._supplement(extra, videos, begin, eval_ts)
            index.update(videos.values())
        males, females = roster.score(index, drop_zero=True, **params)
        stats["merged_videos"] = len(videos)
        if dump_cache is not None:
            path = dump_cache if dump_cache.suffix == ".json" else dump_cache / f"{season}-{period_type}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = dict(season=season, eval_ts=eval_ts, half_days=half, matched=matched,
                           videos=[asdict(v) for v in videos.values()])
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf8")
        result = BoardResult(season, period_type, timeutil.iso(timeutil.from_ts(eval_ts)), half,
                             ALGORITHM_VERSION, entries, baseline, stats)
        if publish:
            self.store.publish_board(result, males=males, females=females, appearance_boards=appearance_boards)
        return result

    async def compute_ip_heat(self, target_id: str | int, *, save: bool = True) -> dict:
        target = self.store.load_ip_target(target_id)
        if not target:
            raise LookupError(f"未找到作品 {target_id}")
        first = self.store.load_ip_target(target.ip_id) or target
        if target.is_sensitive or first.is_sensitive:
            return dict(ip_id=target.ip_id, heat=0, bili_heat=0, quality="rule_override",
                        video_count=0, up_count=0, stats={})
        dates = self.store.ip_dates(target.ip_id)
        if not dates:
            raise ValueError(f"{target.ip_id} 没有首播日")
        begin = _begin(date.fromisoformat(dates[0]))
        now = int(timeutil.ts())
        if begin > now:
            raise ValueError(f"{target.ip_id} 尚未首播")
        denied = {normalize(term) for term in self.store.denied_terms(first.ip_id, first.anime_id)}
        terms = tuple(dict.fromkeys(term for term in (first.ip_name, *first.search_terms)
                                    if normalize(term) not in denied))
        target = replace(first, search_terms=tuple(filter(None, terms)), is_franchise_movie=False,
                         movie_signals=())
        entries, _, stats, _, _ = await self._collect(
            [target], {target.anime_id: (begin, now)}, SEASONAL_HALF_DAYS, now, 1, False, strict=True)
        entry = entries[0]
        # Keep bili_heat in the original units used by historical snapshots and Kizashi.
        heat = round(entry.score / HEAT_SCALE)
        quality = "measured" if entry.video_count else "confirmed_empty"
        if save:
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
    parser.add_argument("--dump-cache", nargs="?", const=Path(CACHE_DIR), type=Path,
                        help="导出视频及番剧归属，可指定 JSON 文件或目录，默认 cache/")
    args = parser.parse_args()
    async with BiliSearchClient() as client:
        result = await HeatEngine(client=client, db_path=args.db_path, concurrency=args.concurrency).run_season(
            args.season, period_type=args.period, publish=not args.no_publish, dump_cache=args.dump_cache)
    print(result.season, result.period_type, result.as_of, result.stats)
    for entry in result.entries:
        print(entry.rank, entry.title, round(entry.score))


if __name__ == "__main__":
    asyncio.run(_main())
