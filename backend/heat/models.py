from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class SearchOutcome(str, Enum):
    VIDEOS = "videos"
    EMPTY = "empty"
    BANNED = "banned"
    PACKET = "packet"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class SearchResult:
    outcome: SearchOutcome
    videos: list[dict]
    num_pages: int | None = None
    error: str = ""
    reason: str = ""
    retry_reason: str = ""


@dataclass(frozen=True, slots=True)
class AnimeTarget:
    anime_id: int
    bgm_id: int | None
    ip_id: str
    ip_name: str
    title: str
    name_jp: str
    anime_type: str
    start_date: str | None
    season: str
    is_franchise_movie: bool
    search_terms: tuple[str, ...]
    movie_signals: tuple[str, ...] = ()
    ban_status: str = "none"
    is_sensitive: bool = False
    ip_aliases: tuple[str, ...] = ()
    sibling_movie_subtitles: tuple[str, ...] = ()
    heat_basis: str | None = None
    blocked_terms: tuple[str, ...] = ()
    sibling_movie_titles: tuple[str, ...] = ()
    side_signals: tuple[str, ...] = ()
    # None for IP snapshots and editions using separate attribution rules.
    cast_names: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class VideoRecord:
    bvid: str
    mid: int
    author: str
    title: str
    tags: tuple[str, ...]
    pubdate: int
    play: int
    like: int
    favorites: int
    danmaku: int
    reply: int
    duration: str


@dataclass(frozen=True, slots=True)
class TopVideoEvidence:
    bvid: str
    title: str
    author: str
    mid: int
    play: int
    pubdate: int
    contribution: float
    contrib_pct: float


@dataclass(frozen=True, slots=True)
class ScoredEntry:
    anime_id: int
    bgm_id: int | None
    ip_id: str
    title: str
    score: float
    rank: int
    season_pct: float
    video_count: int
    up_count: int
    rank_delta: int | None = None
    score_change_pct: float | None = None
    flags: tuple[str, ...] = ()
    top_videos: tuple[TopVideoEvidence, ...] = ()
    char_id: int | None = None


@dataclass(frozen=True, slots=True)
class BoardResult:
    season: str
    period_type: str
    as_of: str
    half_days: float
    algorithm_version: str
    entries: list[ScoredEntry]
    baseline: dict
    stats: dict


@dataclass(frozen=True, slots=True)
class AliasProfile:
    ip_id: str
    anime_id: int | None
    name_jp: str
    primary_name: str
    primary_source: str
    auto_aliases: tuple[str, ...]
    manual_aliases: tuple[str, ...]
    blocked_aliases: tuple[str, ...]
    bili_season_id: int | None
    updated_at: str
