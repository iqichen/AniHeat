from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from math import isfinite, sqrt
from statistics import fmean, median

from backend.heat_index.percentiles import compute_season_percentiles
from backend.version import HEAT_ALGO

from .models import AnimeTarget, ScoredEntry, TopVideoEvidence, VideoRecord

ALGORITHM_VERSION = HEAT_ALGO
HEAT_SCALE = 1000.0
WEEKLY_HALF_DAYS = 7.0
SEASONAL_HALF_DAYS = 90.0
_SHARED_TOP_N = 5
_SHARED_BETA = 0.4
_ANCHOR_TAU = 4.0
_METRICS = ("like", "favorites", "danmaku", "reply")
_MOVIE = ("剧场版", "劇場版", "电影", "映画", "大电影", "Movie", "总集篇")
_FILM_RE = re.compile(r"新?[剧劇][场場]版|大?电影|映画|总集篇|movie", re.I)
_STRUCTURE = re.compile(
    r"第[一二三四五六七八九十百零〇\d]+(?:部分|[季期部幕弹弾章篇话回])|"
    r"(?:part|s(?:eason)?)\d+|\d+(?:st|nd|rd|th)season|(?:前|中|后|後|完结|完結|最终|最終)篇", re.I)
_SUFFIX = re.compile(
    r"\s*(?:第\s*[一二三四五六七八九十\d]+\s*(?:[季期部幕弹弾]|部分)|S(?:eason)?\s*\d+|\d+(?:st|nd|rd|th) Season|Part\.?\s*\d+)\s*$",
    re.I,
)


@lru_cache(maxsize=32768)
def normalize(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text or "").casefold())


def parse_duration_minutes(duration_str: str) -> float:
    seconds = 0
    try:
        for part in str(duration_str).split(":"):
            seconds = seconds * 60 + int(part)
        return max(0, seconds) / 60
    except (ValueError, OverflowError):
        return 1.0


def valid_duration(duration: str) -> bool:
    return 0.25 <= parse_duration_minutes(duration) <= 120.0


def _unique(words: Sequence[str]) -> tuple[str, ...]:
    seen = {}
    for word in words:
        if key := normalize(word):
            seen.setdefault(key, word.strip())
    return tuple(seen.values())


@lru_cache(maxsize=8192)
def movie_core(text: str, ip_name: str = "") -> str:
    key = normalize(text)
    if ip_name:
        key = key.replace(normalize(ip_name), "")
    return _STRUCTURE.sub("", _FILM_RE.sub("", key)).strip("0123456789")


def extract_movie_signals(title: str, ip_name: str) -> tuple[str, ...]:
    core = movie_core(title, ip_name)
    return (*_MOVIE, core) if core else _MOVIE


def has_distinct_subtitle(target: AnimeTarget) -> bool:
    return bool(movie_core(target.title, target.ip_name))


def valid_movie_primary(term: str) -> bool:
    return len(normalize(term)) >= 3 and not _SUFFIX.fullmatch(term.strip()) and bool(movie_core(term))


def derive_search_terms(title: str, ip_name: str, auto_aliases: Sequence[str],
                        manual_aliases: Sequence[str], is_franchise_movie: bool, *,
                        movie_primary: str = "") -> tuple[str, ...]:
    if is_franchise_movie:
        cores = extract_movie_signals(title, ip_name)[len(_MOVIE):]
        extra = [s for s in auto_aliases if valid_movie_primary(s)]
        terms = [*cores, *manual_aliases]
        if valid_movie_primary(movie_primary):
            terms.append(movie_primary)
        terms.extend([f"{ip_name} 剧场版" if ip_name else title, *extra])
        return _unique([s for s in terms if movie_core(s) and normalize(s) != normalize(ip_name)])[:4]
    left = re.split(r"[～~：:]|\s+[-—]\s+", title, 1)[0]
    core = _SUFFIX.sub("", left if len(normalize(left)) >= 3 else title).strip()
    if len(normalize(core)) < 3:
        core = title
    return _unique([core or title or ip_name, *manual_aliases, *auto_aliases])[:4]


def video_tags(video: dict) -> Sequence[str]:
    tags = (video.get("parsed_tags") or video.get("tags") or video.get("tag")
            or video.get("parsed_tags_lower") or video.get("parsed_tags_set") or ())
    if isinstance(tags, str):
        return re.split("[,，]", tags)
    if isinstance(tags, (list, tuple, set, frozenset)):
        return tuple(t for t in tags if isinstance(t, str))
    return ()


def _sibling_only(target: AnimeTarget, fields: Sequence[str]) -> bool:
    own = movie_core(target.title, target.ip_name)
    if own and any(own in field for field in fields):
        return False
    return any(key in field for key in target.sibling_movie_subtitles for field in fields)


def compute_video_relevance(video: VideoRecord, target: AnimeTarget, long_keys=()) -> bool:
    tags = [normalize(t) for t in video.tags]
    title = normalize(video.title)

    def tagged(terms):
        return any(key in tag for term in terms if (key := normalize(term)) for tag in tags)

    terms = target.search_terms
    if target.is_franchise_movie:
        if target.sibling_movie_subtitles and _sibling_only(target, (title, *tags)):
            return False
        terms = tuple(s for s in terms if movie_core(s))
    tag_hit = tagged(terms)
    title_hit = any(k in title for t in terms if (k := normalize(t)))
    return title_hit or (tag_hit and not any(key in title for key in long_keys))


def compute_dynamic_baseline(all_videos: Sequence[VideoRecord]) -> dict:
    valid = [v for v in all_videos if v.play > 0 and valid_duration(v.duration)]
    plays = sorted(v.play for v in valid)
    if not plays:
        return {"p0": 0.0, "rates": dict.fromkeys(_METRICS, 0.0)}
    i, remainder = divmod(len(plays) - 1, 4)
    p0 = float(plays[i])
    if remainder:
        p0 += (plays[i + 1] - plays[i]) * remainder / 4
    total = sum(plays)
    rates = {}
    for key in _METRICS:
        counts = [getattr(v, key) for v in valid]
        rates[key] = median(x / v.play for x, v in zip(counts, valid)) or sum(counts) / total
    return {"p0": p0, "rates": rates}


Contribution = tuple[VideoRecord, float]


@dataclass(frozen=True, slots=True)
class RawScore:
    total: float
    video_count: int
    up_count: int
    items: list[Contribution]


def _contribution_order(item: Contribution) -> tuple[float, str]:
    video, value = item
    return -value, video.bvid


def raw_contributions(videos: Sequence[VideoRecord], baseline: dict, *, half_days: float,
                      eval_ts: int) -> RawScore:
    """单实体 L2 热度、视频数、UP 数与反投影证据。"""
    if not isfinite(half_days) or half_days <= 0:
        raise ValueError("half_days 必须为正数")
    p0 = baseline["p0"]
    rates = baseline.get("rates", baseline)
    metrics = [(key, rates.get(key, 0.0)) for key in _METRICS]
    if not isfinite(p0) or p0 < 0 or any(not isfinite(r) or r < 0 for _, r in metrics):
        raise ValueError("基线播放量和互动率必须为非负有限数")
    squares = defaultdict(float)
    items = []
    for v in videos:
        if v.play <= 0 or not valid_duration(v.duration) or v.pubdate > eval_ts:
            continue
        quality = fmean(
            sqrt((1 + (getattr(v, key) + r * p0) / (r * (v.play + p0))) / 2) if r else 1.0
            for key, r in metrics
        )
        age = max(eval_ts - v.pubdate, 0) / 86400
        score = sqrt(v.play) * quality / (1 + (age / half_days) ** 2) * HEAT_SCALE
        squared = score ** 2
        group = ("mid", v.mid) if v.mid else ("bvid", v.bvid)
        squares[group] += squared
        items.append((v, group, squared))
    ups = {group: sqrt(x) for group, x in squares.items()}
    total = sum(ups.values(), 0.0)
    contributions = [(v, x / ups[group]) for v, group, x in items if ups[group]]
    contributions.sort(key=_contribution_order)
    return RawScore(total, len(items), len(ups), contributions)


def _evidence(items: Sequence[Contribution], total: float, limit: int) -> tuple[TopVideoEvidence, ...]:
    """占比的分母为全量得分，截断展示不重新归一化。"""
    if total <= 0 or limit <= 0:
        return ()
    return tuple(TopVideoEvidence(v.bvid, v.title, v.author, v.mid, v.play, v.pubdate, c, c / total)
                 for v, c in items[:limit])


def score_videos(videos: Sequence[VideoRecord], baseline: dict, *, half_days: float, eval_ts: int,
                 top_k_videos: int = 3):
    raw = raw_contributions(videos, baseline, half_days=half_days, eval_ts=eval_ts)
    return raw.total, raw.video_count, raw.up_count, _evidence(raw.items, raw.total, top_k_videos)


def _soft_anchor(items: list[Contribution], target: AnimeTarget) -> tuple[float, list[Contribution]]:
    """A1 仅折减系列电影的泛 IP 贡献，精确命中保留全额。"""
    ip_terms = {normalize(s) for s in (target.ip_name, *target.ip_aliases) if normalize(s)}
    specific = {movie_core(target.title, target.ip_name)}
    specific.update(normalize(s) for s in target.search_terms
                    if normalize(s) not in ip_terms and movie_core(s, target.ip_name))

    def exact_match(video: VideoRecord) -> bool:
        fields = (normalize(video.title), *map(normalize, video.tags))
        return (any(key in field for key in specific for field in fields)
                or (any(key in field for key in ip_terms for field in fields)
                    and any(_FILM_RE.search(field) for field in fields)))

    exact, broad = [], []
    for item in items:
        (exact if exact_match(item[0]) else broad).append(item)
    exact_heat = sum(c for _, c in exact)
    broad_heat = sum(c for _, c in broad)
    if not exact_heat:
        return 0.0, []
    # A1: p = 0.5
    discount = sqrt(exact_heat / (exact_heat + _ANCHOR_TAU * broad_heat))
    exact.extend((v, c * discount) for v, c in broad)
    exact.sort(key=_contribution_order)
    return exact_heat + broad_heat * discount, exact


class SharedTopFive:
    """冻结原始 Top 5。番剧按 IP 去重，角色在每部番内按角色 ID 去重。"""

    def __init__(self, candidates: Iterable[tuple[str | int, RawScore]]) -> None:
        roots: dict[str, dict[str | int, float]] = defaultdict(dict)
        for entity_id, raw in candidates:
            if raw.total <= 0:
                continue
            root = sqrt(raw.total)  # gamma = 0.5
            for video, _ in raw.items[:_SHARED_TOP_N]:
                group = roots[video.bvid]
                group[entity_id] = max(group.get(entity_id, 0.0), root)
        self._scales = {bvid: len(group) ** _SHARED_BETA / sum(group.values())
                        for bvid, group in roots.items() if len(group) > 1}

    def finalize(
        self, raw: RawScore, limit: int, *, target: AnimeTarget | None = None,
    ) -> tuple[float, tuple[TopVideoEvidence, ...]]:
        if raw.total <= 0:
            return 0.0, ()
        total, items = raw.total, raw.items
        head = items[:_SHARED_TOP_N]
        if any(v.bvid in self._scales for v, _ in head):
            root = sqrt(total)
            items = items.copy()
            for index, (video, value) in enumerate(head):
                scale = self._scales.get(video.bvid)
                if scale is not None:
                    items[index] = video, value * min(1.0, scale * root)
            total = sum(c for _, c in items)
            items.sort(key=_contribution_order)
        if target and target.is_franchise_movie and has_distinct_subtitle(target):
            total, items = _soft_anchor(items, target)
        return total, _evidence(items, total, limit)


def score_season_pool(targets: Sequence[AnimeTarget], videos_by_anime: dict[int, Sequence[VideoRecord]],
                      *, half_days: float, eval_ts: int, baseline: dict | None = None,
                      top_k_videos: int = 3) -> tuple[list[ScoredEntry], dict]:
    if not isfinite(half_days) or half_days <= 0:
        raise ValueError("half_days 必须为正数")
    normal = [t for t in targets if not t.is_sensitive]
    # Cached pools may predate sibling filtering. Exclude before baseline and UP-L2.
    pools = {}
    for t in normal:
        videos = videos_by_anime.get(t.anime_id, ())
        if t.is_franchise_movie and t.sibling_movie_subtitles:
            videos = [v for v in videos if not _sibling_only(t, (normalize(v.title), *map(normalize, v.tags)))]
        pools[t.anime_id] = videos
    if baseline is None:
        pool = {v.bvid: v for videos in pools.values() for v in videos
                if v.play > 0 and valid_duration(v.duration) and v.pubdate <= eval_ts}
        baseline = compute_dynamic_baseline(list(pool.values()))
    candidates = [(t, raw_contributions(pools[t.anime_id], baseline,
                                        half_days=half_days, eval_ts=eval_ts)) for t in normal]
    budget = SharedTopFive((t.ip_id, raw) for t, raw in candidates)
    entries = []
    for t, raw in candidates:
        score, top = budget.finalize(raw, top_k_videos, target=t)
        entries.append(ScoredEntry(t.anime_id, t.bgm_id, t.ip_id, t.title, score, 0, 0.0,
                                   raw.video_count, raw.up_count, top_videos=top))
    winners = {}
    for entry in sorted(entries, key=lambda e: (-e.score, e.anime_id)):
        winners.setdefault(entry.ip_id, entry)
    percentiles = compute_season_percentiles([e.score for e in winners.values()])
    ranked = [replace(e, rank=i, season_pct=p) for i, (e, p) in
              enumerate(zip(winners.values(), percentiles), 1)]
    for t in targets:
        if t.is_sensitive:
            ranked.append(ScoredEntry(t.anime_id, t.bgm_id, t.ip_id, t.title, 0.0, len(ranked) + 1,
                                      0.0, 0, 0, flags=("SENSITIVE",)))
    return ranked, baseline
