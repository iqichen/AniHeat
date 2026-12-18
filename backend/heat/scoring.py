from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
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
_METRICS = ("like", "favorites", "danmaku", "reply")
_MOVIE = ("剧场版", "电影", "映画", "大电影")
_FILM_RE = re.compile(r"新?[剧劇][场場]版|大?电影|映画|总集篇|前篇|后篇")
_SUFFIX = re.compile(
    r"\s*(?:第\s*[一二三四五六七八九十\d]+\s*(?:[季期部幕弹弾]|部分)|S(?:eason)?\s*\d+|\d+(?:st|nd|rd|th) Season|Part\.?\s*\d+)\s*$",
    re.I,
)
_LEAD_SEASON = re.compile(r"^\s*(?:第\s*[一二三四五六七八九十\d]+\s*(?:[季期部幕弹弾]|部分)|Part\.?\s*\d+|Season\s*\d+)\s*", re.I)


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


def extract_movie_signals(title: str, ip_name: str) -> tuple[str, ...]:
    rest = _FILM_RE.sub("", title)
    if ip_name:
        rest = re.sub(re.escape(ip_name), "", rest, flags=re.I)
    rest = _SUFFIX.sub("", _LEAD_SEASON.sub("", rest)).strip(" ：:～~-—·《》「」【】〈〉（）()[]！!？?")
    parts = re.split(r"[：:～~]|(?:\s+[-—]\s+)", rest)
    cores = [_SUFFIX.sub("", _LEAD_SEASON.sub("", s)).strip(" ！!？?") for s in (parts[-1].strip(), rest)]
    cores = [s for s in cores if len(normalize(s)) >= 3 and normalize(s) != normalize(ip_name)]
    return _unique([*_MOVIE, *cores])


def derive_search_terms(title: str, ip_name: str, auto_aliases: Sequence[str],
                        manual_aliases: Sequence[str], is_franchise_movie: bool, *,
                        movie_primary: str = "") -> tuple[str, ...]:
    if is_franchise_movie:
        cores = extract_movie_signals(title, ip_name)[len(_MOVIE):]
        extra = [s for s in auto_aliases if normalize(s) != normalize(ip_name)
                 and len(normalize(s)) >= 3 and not _SUFFIX.fullmatch(s.strip())]
        terms = [*cores[:1], *manual_aliases, *extra, f"{ip_name} 剧场版" if ip_name else title]
        if len(normalize(movie_primary)) >= 3 and not _SUFFIX.fullmatch(movie_primary.strip()):
            terms.append(movie_primary)
        return _unique([s for s in terms if normalize(s) != normalize(ip_name)])[:4]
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


def compute_video_relevance(video: VideoRecord, target: AnimeTarget, long_keys=()) -> bool:
    tags = [normalize(t) for t in video.tags]
    title = normalize(video.title)

    def tagged(terms):
        return any(key in tag for term in terms if (key := normalize(term)) for tag in tags)

    terms = target.search_terms
    tag_hit = tagged(terms)
    title_hit = any(k in title for t in terms if (k := normalize(t)))
    if target.is_franchise_movie:
        ip = normalize(target.ip_name)
        tag_hit |= bool(ip and any(ip in t for t in tags) and tagged(target.movie_signals))
        title_hit |= bool(ip and ip in title and any(normalize(s) in title for s in target.movie_signals))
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


def score_videos(videos: Sequence[VideoRecord], baseline: dict, *, half_days: float, eval_ts: int,
                 top_k_videos: int = 3):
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
        squares[v.mid] += score ** 2
        items.append((v, score ** 2))
    ups = {mid: sqrt(x) for mid, x in squares.items()}
    total = sum(ups.values(), 0.0)
    contributions = [(v, x / ups[v.mid]) for v, x in items if ups[v.mid]]
    contributions.sort(key=lambda pair: (-pair[1], pair[0].bvid))
    top = tuple(TopVideoEvidence(v.bvid, v.title, v.author, v.mid, v.play, v.pubdate, c, c / total)
                for v, c in contributions[:max(0, top_k_videos)])
    return total, len(items), len(ups), top


def score_season_pool(targets: Sequence[AnimeTarget], videos_by_anime: dict[int, Sequence[VideoRecord]],
                      *, half_days: float, eval_ts: int, baseline: dict | None = None,
                      top_k_videos: int = 3) -> tuple[list[ScoredEntry], dict]:
    if not isfinite(half_days) or half_days <= 0:
        raise ValueError("half_days 必须为正数")
    normal = [t for t in targets if not t.is_sensitive]
    if baseline is None:
        pool = {v.bvid: v for t in normal for v in videos_by_anime.get(t.anime_id, ())
                if v.play > 0 and valid_duration(v.duration) and v.pubdate <= eval_ts}
        baseline = compute_dynamic_baseline(list(pool.values()))
    entries = []
    for t in normal:
        total, count, up_count, top = score_videos(
            videos_by_anime.get(t.anime_id, ()), baseline, half_days=half_days, eval_ts=eval_ts,
            top_k_videos=top_k_videos)
        entries.append(ScoredEntry(t.anime_id, t.bgm_id, t.ip_id, t.title, total, 0, 0.0,
                                   count, up_count, top_videos=top))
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
