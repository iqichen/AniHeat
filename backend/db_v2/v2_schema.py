"""AniHeat 单库 V2。"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

SCHEMA_VERSION = 2


def season_key(value: str) -> str:
    """库内用 YYYY-MM，兼容目录中的中文季度和文件名格式。"""
    match = re.fullmatch(r"(\d{4})(?:[-_/]|年)(0?[147]|10)月?", str(value).strip())
    if match:
        return f"{match[1]}-{int(match[2]):02d}"
    return value


SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY, value TEXT NOT NULL
);

-- 主数据
CREATE TABLE IF NOT EXISTS ip (
    ip_id TEXT PRIMARY KEY, name_cn TEXT, name_jp TEXT, source_type TEXT,
    pixiv_query TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS anime (
    anime_id INTEGER PRIMARY KEY AUTOINCREMENT, ip_id TEXT REFERENCES ip(ip_id),
    ip_order INTEGER, is_split_cour INTEGER NOT NULL DEFAULT 0,
    is_ongoing INTEGER NOT NULL DEFAULT 0, bgm_id INTEGER UNIQUE,
    mal_id INTEGER, anilist_id INTEGER, bili_season_id INTEGER,
    name_cn TEXT, name_jp TEXT, name_en TEXT, cover_url TEXT, season TEXT,
    start_date TEXT, end_date TEXT, episodes INTEGER, type TEXT, airing_status TEXT,
    studio TEXT, tags TEXT, streaming TEXT, anime_drive TEXT, source_type_override TEXT,
    broadcast_slot TEXT, broadcast_day TEXT, tv_station_count INTEGER, director TEXT,
    story_open INTEGER, in_kizashi INTEGER NOT NULL DEFAULT 1, exclude_reason TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_anime_ip ON anime(ip_id, ip_order);
CREATE INDEX IF NOT EXISTS ix_anime_season ON anime(season, start_date);
CREATE INDEX IF NOT EXISTS ix_anime_mal ON anime(mal_id);
CREATE INDEX IF NOT EXISTS ix_anime_anilist ON anime(anilist_id);
CREATE TABLE IF NOT EXISTS character (
    char_id INTEGER PRIMARY KEY AUTOINCREMENT, ip_id TEXT REFERENCES ip(ip_id),
    bgm_char_id INTEGER UNIQUE, anilist_char_id INTEGER UNIQUE,
    name_cn TEXT NOT NULL, name_jp TEXT,
    gender TEXT NOT NULL DEFAULT 'U' CHECK(gender IN ('M','F','X','U')),
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','hidden')),
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_character_ip ON character(ip_id);
CREATE TABLE IF NOT EXISTS appearance (
    anime_id INTEGER NOT NULL REFERENCES anime(anime_id) ON DELETE CASCADE,
    char_id INTEGER NOT NULL REFERENCES character(char_id) ON DELETE CASCADE,
    has_cv INTEGER NOT NULL DEFAULT 1, bgm_relation TEXT, PRIMARY KEY(anime_id, char_id)
);
CREATE INDEX IF NOT EXISTS ix_appearance_char ON appearance(char_id);
CREATE TABLE IF NOT EXISTS alias (
    alias_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL CHECK(entity_type IN ('ip','anime','char')),
    entity_id TEXT NOT NULL, term TEXT NOT NULL, term_norm TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT 'manual' CHECK(origin IN ('moegirl','bgm','bili','anilist','manual','v1_ref')),
    verdict TEXT NOT NULL DEFAULT 'allow' CHECK(verdict IN ('allow','deny')),
    match_mode TEXT NOT NULL DEFAULT 'exact' CHECK(match_mode IN ('exact','bare_ok','persona')),
    updated_at TEXT, UNIQUE(entity_type, entity_id, term_norm, verdict)
);
DROP INDEX IF EXISTS ix_alias_entity;
CREATE INDEX IF NOT EXISTS ix_alias_norm ON alias(term_norm);
CREATE TABLE IF NOT EXISTS producer (
    producer_id INTEGER PRIMARY KEY AUTOINCREMENT, mal_producer_id INTEGER UNIQUE,
    name TEXT NOT NULL, name_jp TEXT, aliases TEXT, category TEXT
);
CREATE TABLE IF NOT EXISTS anime_producer (
    anime_id INTEGER NOT NULL REFERENCES anime(anime_id) ON DELETE CASCADE,
    producer_id INTEGER NOT NULL REFERENCES producer(producer_id) ON DELETE CASCADE,
    role TEXT NOT NULL, source TEXT, evidence_url TEXT, captured_at TEXT,
    PRIMARY KEY(anime_id, producer_id, role)
);
CREATE INDEX IF NOT EXISTS ix_producer_anime ON anime_producer(producer_id, anime_id);
CREATE TABLE IF NOT EXISTS source_work (
    source_id INTEGER PRIMARY KEY AUTOINCREMENT, anilist_id INTEGER UNIQUE,
    title TEXT NOT NULL, source_type TEXT, status TEXT, volumes INTEGER,
    chapters INTEGER, evidence_url TEXT, verified_at TEXT
);
CREATE TABLE IF NOT EXISTS anime_source (
    anime_id INTEGER NOT NULL REFERENCES anime(anime_id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES source_work(source_id) ON DELETE CASCADE,
    is_primary INTEGER NOT NULL DEFAULT 1, adapted_volume REAL, adapted_chapter REAL,
    adaptation_note TEXT, evidence_url TEXT, verified_at TEXT, PRIMARY KEY(anime_id, source_id)
);
CREATE INDEX IF NOT EXISTS ix_source_anime ON anime_source(source_id, anime_id);
CREATE TABLE IF NOT EXISTS sequel_label (
    anime_id INTEGER PRIMARY KEY REFERENCES anime(anime_id) ON DELETE CASCADE,
    status TEXT, s2_announce_date TEXT, sequel_anime_id INTEGER REFERENCES anime(anime_id),
    announce_kind TEXT, evidence_url TEXT, published_at TEXT, verified_at TEXT,
    exclusion_reason TEXT, note TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_sequel_status ON sequel_label(status, s2_announce_date);

-- 热度与初筛
CREATE TABLE IF NOT EXISTS char_screen (
    season TEXT NOT NULL, anime_id INTEGER NOT NULL REFERENCES anime(anime_id) ON DELETE CASCADE,
    char_id INTEGER NOT NULL REFERENCES character(char_id) ON DELETE CASCADE,
    bgm_collects INTEGER NOT NULL DEFAULT 0, bgm_comments INTEGER NOT NULL DEFAULT 0,
    bili_tag_use INTEGER NOT NULL DEFAULT 0, has_cv INTEGER NOT NULL DEFAULT 1,
    screen_score REAL NOT NULL DEFAULT 0,
    decision TEXT NOT NULL DEFAULT 'keep' CHECK(decision IN ('keep','drop','manual')),
    screened_at TEXT NOT NULL, PRIMARY KEY(season, anime_id, char_id)
);
CREATE TABLE IF NOT EXISTS video_pool (
    bvid TEXT PRIMARY KEY, mid INTEGER NOT NULL DEFAULT 0, author TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '', tags_json TEXT NOT NULL DEFAULT '[]',
    pubdate INTEGER NOT NULL DEFAULT 0, play INTEGER NOT NULL DEFAULT 0,
    likes INTEGER NOT NULL DEFAULT 0, favorites INTEGER NOT NULL DEFAULT 0,
    danmaku INTEGER NOT NULL DEFAULT 0, reply INTEGER NOT NULL DEFAULT 0,
    duration TEXT NOT NULL DEFAULT '1:0', last_season TEXT, fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ranking_run (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT, season TEXT NOT NULL,
    period_type TEXT NOT NULL CHECK(period_type IN ('weekly','seasonal')),
    period_key TEXT NOT NULL, as_of TEXT NOT NULL, half_days REAL NOT NULL,
    algorithm_version TEXT NOT NULL, baseline_json TEXT NOT NULL DEFAULT '{}',
    stats_json TEXT NOT NULL DEFAULT '{}', is_current INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)),
    status TEXT NOT NULL DEFAULT 'published' CHECK(status IN ('published','frozen','draft')),
    created_at TEXT NOT NULL, source_board_id INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_ranking_run_current ON ranking_run(season, period_type) WHERE is_current = 1;
CREATE INDEX IF NOT EXISTS ix_ranking_run_period ON ranking_run(period_type, period_key, as_of DESC);
CREATE TABLE IF NOT EXISTS ranking_entry (
    run_id INTEGER NOT NULL REFERENCES ranking_run(run_id) ON DELETE CASCADE,
    entity_type TEXT NOT NULL DEFAULT 'anime' CHECK(entity_type IN ('anime','char_m','char_f')),
    entity_id TEXT NOT NULL, anime_id INTEGER REFERENCES anime(anime_id),
    char_id INTEGER REFERENCES character(char_id), ip_id TEXT REFERENCES ip(ip_id),
    title TEXT NOT NULL, rank INTEGER NOT NULL,
    score REAL NOT NULL, season_pct REAL NOT NULL, video_count INTEGER NOT NULL DEFAULT 0,
    up_count INTEGER NOT NULL DEFAULT 0, rank_delta INTEGER, score_change_pct REAL,
    flags_json TEXT NOT NULL DEFAULT '[]', PRIMARY KEY(run_id, entity_type, entity_id)
);
CREATE TABLE IF NOT EXISTS ranking_top_video (
    run_id INTEGER NOT NULL REFERENCES ranking_run(run_id) ON DELETE CASCADE,
    entity_type TEXT NOT NULL DEFAULT 'anime', entity_id INTEGER NOT NULL,
    position INTEGER NOT NULL, bvid TEXT NOT NULL, title TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '', mid INTEGER NOT NULL DEFAULT 0,
    play INTEGER NOT NULL DEFAULT 0, pubdate INTEGER NOT NULL DEFAULT 0,
    contribution REAL NOT NULL, contrib_pct REAL NOT NULL,
    PRIMARY KEY(run_id, entity_type, entity_id, position)
);
CREATE INDEX IF NOT EXISTS ix_video_pool_pubdate ON video_pool(pubdate);
CREATE INDEX IF NOT EXISTS ix_video_season ON video_pool(last_season);
CREATE INDEX IF NOT EXISTS ix_run_season ON ranking_run(season, period_type, is_current);
CREATE INDEX IF NOT EXISTS ix_entry_rank ON ranking_entry(run_id, entity_type, rank);

-- 预测快照
CREATE TABLE IF NOT EXISTS anime_metric_snapshot (
    anime_id INTEGER NOT NULL REFERENCES anime(anime_id), captured_at TEXT NOT NULL,
    source TEXT NOT NULL, mal_score REAL, mal_members INTEGER, bgm_score REAL,
    bgm_votes INTEGER, bgm_wish INTEGER, bgm_doing INTEGER, bgm_collect INTEGER,
    bgm_on_hold INTEGER, bgm_dropped INTEGER, anilist_popularity INTEGER,
    anilist_favourites INTEGER, quality TEXT NOT NULL, batch_id TEXT,
    PRIMARY KEY(anime_id, captured_at, source)
);
DROP INDEX IF EXISTS ix_metric_time;
CREATE TABLE IF NOT EXISTS ip_metric_snapshot (
    ip_id TEXT NOT NULL REFERENCES ip(ip_id), captured_at TEXT NOT NULL,
    source TEXT NOT NULL, bili_heat INTEGER, pixiv_illusts INTEGER, pixiv_query TEXT,
    quality TEXT NOT NULL, batch_id TEXT, PRIMARY KEY(ip_id, captured_at, source)
);
CREATE TABLE IF NOT EXISTS source_snapshot (
    anime_id INTEGER NOT NULL REFERENCES anime(anime_id),
    source_id INTEGER NOT NULL REFERENCES source_work(source_id), captured_at TEXT NOT NULL,
    source_status TEXT, source_volumes INTEGER, source_chapters INTEGER,
    adapted_volume REAL, adapted_chapter INTEGER, evidence_url TEXT, published_at TEXT,
    quality TEXT NOT NULL, batch_id TEXT, PRIMARY KEY(anime_id, source_id, captured_at)
);
CREATE TABLE IF NOT EXISTS curve_snapshot (
    as_of TEXT NOT NULL, model_version TEXT NOT NULL,
    anime_id INTEGER NOT NULL REFERENCES anime(anime_id), ip_id TEXT REFERENCES ip(ip_id),
    p_total REAL NOT NULL, p_remain REAL, p_next_30 REAL, p_next_90 REAL,
    window_start TEXT, window_end TEXT, window_prob REAL, announced INTEGER NOT NULL,
    announce_date TEXT, status TEXT, PRIMARY KEY(as_of, model_version, anime_id)
);
CREATE INDEX IF NOT EXISTS ix_curve_anime ON curve_snapshot(anime_id, as_of);
CREATE INDEX IF NOT EXISTS ix_curve_window ON curve_snapshot(as_of, model_version, announced, window_prob DESC);
"""


@contextmanager
def open_v2(path, readonly=False, *, timeout=5):
    """只读连接不建库、不切换日志模式；写连接正常退出时提交。"""
    uri = Path(path).resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rwc")
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
        if not readonly:
            db.execute("PRAGMA journal_mode = WAL")
        with db:
            yield db


def init_v2_db(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open_v2(path) as db:
        db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        db.execute("INSERT OR IGNORE INTO schema_meta VALUES ('schema_version', ?)",
                   (str(SCHEMA_VERSION),))
        version = db.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0]
        if version != str(SCHEMA_VERSION):
            raise ValueError(f"不兼容的 schema_version={version}")
