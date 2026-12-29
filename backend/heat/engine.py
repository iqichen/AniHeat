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

from .board_quality import STAGE_SIZE, board_quality, stage_queries
from .character import CharacterHeatEngine, VideoIndex
from .client import BiliSearchClient
from .models import AnimeTarget, BoardResult, SearchOutcome, SearchResult, VideoRecord
from .scoring import (
    ALGORITHM_VERSION, HEAT_SCALE, SEASONAL_HALF_DAYS, WEEKLY_HALF_DAYS,
    compute_video_relevance, normalize, prefer_video, score_season_pool, valid_duration, valid_video, video_tags,
    work_weight,
)
from .store import HeatStore


class SearchUnavailable(RuntimeError):
    """所有有效搜索均失败，不能将本次结果记作零热度。"""


def _note_page(health, result, stage, query, anime_id=None):
    """Count logical pages, including a shared search once for each work it covers."""
    health["pages"] += 1
    failed = result.outcome not in (SearchOutcome.VIDEOS, SearchOutcome.EMPTY)
    if result.retry_reason:
        retries = health["retries"]
        retries[result.retry_reason] = retries.get(result.retry_reason, 0) + 1
        health["recovered"] += int(not failed)
    if failed:
        reason = result.reason or result.outcome.value
        failures = health["failures"]
        failures[reason] = failures.get(reason, 0) + 1
        if len(health["examples"]) < 12:
            term, order, page = query
            health["examples"].append(dict(stage=stage, anime_id=anime_id, term=term[:64],
                                           order=order, page=page, reason=reason))


def _record(raw: dict) -> VideoRecord | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("bvid"), str) or not raw["bvid"].strip():
        return None
    if not isinstance(raw.get("title", ""), str):
        return None
    duration = str(raw.get("duration", ""))
    if not valid_duration(duration):
        return None

    def number(*names: str) -> int:
        for name in names:
            value = raw.get(name)
            if value is None:
                continue
            if isinstance(value, str) and value.strip().isdecimal():
                value = int(value)
            # Clamping an overflowing play count would make a damaged
            # snapshot outrank every valid snapshot of the same BV.
            if type(value) is not int or not 0 <= value < 2**63:
                raise ValueError(name)
            return value
        return 0

    try:
        return VideoRecord(raw["bvid"].strip(), number("mid"), str(raw.get("author") or ""),
                           unescape(re.sub("<[^>]+>", "", raw.get("title") or "")), tuple(video_tags(raw)),
                           number("pubdate"), number("play"), number("like", "likes"),
                           number("favorites", "favorite"), number("danmaku", "video_review"),
                           number("reply", "review"), duration)
    except ValueError:
        return None


# Retrieval limits are independent of the time decay in scoring.py.
PREMIERE_LEAD_DAYS = 30


def _begin(start: date) -> int:
    return int(timeutil.day_start(start - timedelta(days=PREMIERE_LEAD_DAYS)).timestamp())


def _window(target: AnimeTarget, start: date, eval_ts: int, *, weekly: bool = False) -> tuple[int, int]:
    try:
        first = date.fromisoformat(target.start_date[:10]) if target.start_date else start
    except ValueError:
        first = start
    if weekly and target.heat_basis != "bili_discussion":
        first = min(start, first)
    return _begin(first), eval_ts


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
        # A BV can be returned for two works with different metadata. Only keep
        # the snapshot that passed this particular work's relevance and cutoff.
        matched: dict[int, dict[str, VideoRecord]] = {t.anime_id: {} for t in targets}
        winners: dict[int, tuple[str, SearchResult]] = {}
        specific: dict[int, tuple[str, SearchResult]] = {}
        first_outcomes = {t.anime_id: Counter() for t in targets}
        outcomes = Counter()
        health = dict(pages=0, retries={}, recovered=0, failures={}, examples=[])
        sem = asyncio.Semaphore(self.concurrency)

        async def page(t: AnimeTarget, term: str, order: str, n: int) -> tuple[SearchResult, float]:
            begin, end = windows[t.anime_id]
            result = await self._search(sem, term, order, n, begin, end)
            _note_page(health, result, "anime", (term, order, n), t.anime_id)
            outcomes[result.outcome.value] += 1
            if n == 1 and order in ("click", "pubdate"):
                first_outcomes[t.anime_id][result.outcome.value] += 1
            if result.outcome != SearchOutcome.VIDEOS:
                return result, 0
            seen = {}
            series = replace(t, side_signals=()) if t.side_signals else None
            for raw in result.videos:
                video = _record(raw)
                if not video or video.pubdate < begin or not valid_video(video, eval_ts=end):
                    continue
                if compute_video_relevance(video, t, long_keys):
                    seen[video.bvid] = prefer_video(seen.get(video.bvid), video)
                elif series and compute_video_relevance(video, series, long_keys):
                    # Series clips can still identify characters from the ongoing show.
                    videos[video.bvid] = prefer_video(videos.get(video.bvid), video)
            pool = matched[t.anime_id]
            for key, video in seen.items():
                pool[key] = prefer_video(pool.get(key), video)
                videos[key] = prefer_video(videos.get(key), video)
            return result, sum(v.play * work_weight(v, t) for v in seen.values())

        async def screen(t: AnimeTarget):
            best = -1
            best_specific = 0
            for term in t.search_terms:
                result, plays = await page(t, term, "click", 1)
                if result.outcome == SearchOutcome.EMPTY:
                    plays = -1
                elif result.outcome != SearchOutcome.VIDEOS:
                    continue
                if t.anime_id not in winners or plays > best:
                    winners[t.anime_id] = term, result
                    best = plays
                if normalize(term) != normalize(t.ip_name) and plays > best_specific:
                    specific[t.anime_id] = term, result
                    best_specific = plays

        async def fetch_recent(t: AnimeTarget):
            if t.search_terms:
                primary = t.search_terms[0]
                recent, _ = await page(t, primary, "pubdate", 1)
                if recent.outcome == SearchOutcome.VIDEOS and t.anime_id not in winners:
                    winners[t.anime_id] = primary, SearchResult(SearchOutcome.EMPTY, [])

        async def deepen(t: AnimeTarget):
            term, first = winners[t.anime_id]
            await more_pages(t, term, first)
            # An ambiguous two-character series query can crowd out the
            # edition's own results. Keep one more specific search in this case.
            if (t.cast_names is not None and len(normalize(term)) == 2
                    and normalize(term) == normalize(t.ip_name) and t.anime_id in specific):
                await more_pages(t, *specific[t.anime_id])

        async def more_pages(t, term, first):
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
            pool = {aid: list(rows.values()) for aid, rows in matched.items()}
            return score_season_pool(valid + sensitive, pool, half_days=half_days, eval_ts=eval_ts)

        def reject_incomplete(reason):
            error = SearchUnavailable if outcomes["packet"] or outcomes["error"] else RuntimeError
            raise error(f"{reason}，拒绝写入零热度 {dict(outcomes)}，失败分类 {health['failures']}")

        if targets and not any(t.search_terms for t in targets):
            raise ValueError("没有可用搜索词")
        await stage("screen", targets, screen)
        # Only click results should determine which targets get deep searches.
        rough, _ = score()
        # The quota is measured in series. A sibling's own query can surface
        # additional videos, but a failed first page has no winner to deepen.
        selected = {e.ip_id for e in rough[:max(0, deep_count)]}
        deep = [t for t in targets if t.ip_id in selected and t.anime_id in winners]
        await stage("deep", deep, deepen)
        if weekly:
            await stage("pubdate", targets, fetch_recent)
        if targets and not winners:
            reject_incomplete("BILI_NO_VALID_PAGE 无有效首屏")
        entries, baseline = score()
        if strict and not any(e.video_count for e in entries) and any(
                outcomes[k.value] for k in (SearchOutcome.ERROR, SearchOutcome.PACKET, SearchOutcome.BANNED)):
            reject_incomplete("BILI_INCOMPLETE 搜索不完整")
        gaps = {str(aid): dict(c) for aid, c in first_outcomes.items() if aid not in winners}
        stats = dict(targets=len(targets), sensitive=len(sensitive), deep=len(deep), videos=len(videos),
                     outcomes=dict(outcomes), missing_first_pages=len(gaps), missing_work_outcomes=gaps,
                     search_health=health)
        return entries, baseline, stats, videos, {aid: matched[aid] for aid in matched if aid in winners}

    async def _supplement(self, plan, videos, begin, end, *, observed=None, starts=None,
                          health=None, stage="character"):
        sem = asyncio.Semaphore(self.concurrency)
        queries = {q: (starts or {}).get(q[0], begin) for q in plan}
        results = await asyncio.gather(*(self._search(sem, *q, lower, end) for q, lower in queries.items()))
        for query, result in zip(queries, results):
            if health is not None:
                _note_page(health, result, stage, query)
            if observed is not None:
                observed[query] = result.outcome.value
            if result.outcome != SearchOutcome.VIDEOS:
                continue
            for raw in result.videos:
                video = _record(raw)
                if video and video.pubdate >= queries[query] and valid_video(video, eval_ts=end):
                    videos[video.bvid] = prefer_video(videos.get(video.bvid), video)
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
        weekly = period_type == "weekly"
        windows = {t.anime_id: _window(t, start, eval_ts, weekly=weekly)
                   for t in targets if not t.is_sensitive}
        targets = [t for t in targets if t.is_sensitive or windows[t.anime_id][0] <= eval_ts]
        if not targets:
            raise ValueError(f"{season} 尚无进入热度窗口的作品")
        half = WEEKLY_HALF_DAYS if weekly else SEASONAL_HALF_DAYS
        entries, baseline, stats, videos, matched = await self._collect(
            targets, windows, half, eval_ts, deep_count, weekly, progress_cb)
        roster = CharacterHeatEngine(self.store.db_path).load_season(
            season, known_at=timeutil.from_ts(eval_ts))
        anime_scores = {e.anime_id: e.score for e in entries}
        params = dict(half_days=half, eval_ts=eval_ts, baseline=baseline, anime_scores=anime_scores)
        begin = _begin(start)
        term_starts = {}
        if not weekly:
            # 续播老作没有本季首播日，沿用季初前 30 天。
            term_starts = roster.set_windows(windows, begin, eval_ts)
            begin = min([begin, *(w[0] for w in windows.values())])
        stats["lead_days"] = PREMIERE_LEAD_DAYS
        stats["window_basis"] = "quarter" if weekly else "premiere"

        async def supplement(queries, stage):
            return await self._supplement(queries, videos, begin, eval_ts, observed=observed, starts=term_starts,
                                          health=stats["search_health"], stage=stage)

        def character_pool():
            return (v for v in videos.values() if v.pubdate >= begin)

        index = VideoIndex(character_pool(), eval_ts=eval_ts)
        selected = []
        plan = []
        observed = {}
        if windows and roster.queries:
            # 锁定原有补搜名单，简称不参与抢占名额。
            rough = roster.score(index, include_shorts=False, top_k_videos=0,
                                 merge_identities=False, **params)
            plan = roster.search_plan(rough, weekly, anime_scores=anime_scores, selected=selected)
            if plan:
                stats["character_outcomes"] = await supplement(plan, "character")
                index.update(character_pool())

        # 反哺的 Top 30、UP 数、归属全部冻结在原补搜池，避免简称间接改变门槛。
        appearance_boards = ((), ())
        if publish and not weekly:
            appearance_boards = roster.feedback_roster().score(
                index, include_shorts=False, drop_zero=True, top_k_videos=1,
                merge_identities=False, feedback=True, **params)

        # Skip only requests that already covered the full character window.
        searched = {(term, "click", 1) for t in targets if not t.is_sensitive
                    for term in t.search_terms if windows[t.anime_id][0] <= term_starts.get(term, begin)}
        extra = roster.short_plan(index, selected, searched.union(plan), eval_ts=eval_ts)
        stats["short_queries"] = len(extra)
        stats["short_outcomes"] = {}
        if extra:
            stats["short_outcomes"] = await supplement(extra, "short")
            index.update(character_pool())
        males, females = roster.score(index, drop_zero=True, **params)
        # 不挤占探索名额。只对临时前十尚未查过的规范词补查一次。
        check = stage_queries((males, females), roster.queries, searched.union(observed))
        stats["stage_queries"] = len(check)
        stats["stage_outcomes"] = {}
        if check:
            stats["stage_outcomes"] = await supplement(check, "top10")
            index.update(character_pool())
            males, females = roster.score(index, drop_zero=True, **params)
        stats["stage_coverage"] = {}
        for board in (males, females):
            for e in board[:STAGE_SIZE]:
                term = roster.queries.get(e.char_id)
                query = term, "click", 1
                state = ("derived" if not e.video_count else "no_query" if not term else
                         observed.get(query, "work_search" if query in searched else "not_searched"))
                stats["stage_coverage"][str(e.char_id)] = state
        stats["board_quality"] = {
            "anime": board_quality(entries, kind="anime", eval_ts=eval_ts,
                                   work_ips={t.anime_id: t.ip_id for t in targets}),
            **{kind: board_quality(rows, kind=kind, eval_ts=eval_ts, roster=roster,
                                   anime_scores=anime_scores)
               for kind, rows in (("male", males), ("female", females))},
        }
        stats["merged_videos"] = len(videos)
        stats["scoring_revision"] = "20261229-c15"
        if dump_cache is not None:
            path = dump_cache if dump_cache.suffix == ".json" else dump_cache / f"{season}-{period_type}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            overrides = {aid: [asdict(v) for key, v in rows.items() if videos[key] != v]
                         for aid, rows in matched.items()}
            payload = dict(season=season, period_type=period_type, eval_ts=eval_ts,
                           exported_at=timeutil.iso(), algorithm_version=ALGORITHM_VERSION,
                           scoring_revision=stats["scoring_revision"], half_days=half, character_begin=begin,
                           matched={aid: list(rows) for aid, rows in matched.items()},
                           windows=windows, window_basis=stats["window_basis"],
                           matched_overrides={aid: rows for aid, rows in overrides.items() if rows},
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
                         movie_signals=(), side_signals=(), cast_names=None)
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
