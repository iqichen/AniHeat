"""热度库连接和建表。写连接正常退出时提交，异常时回滚。"""
from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from backend.lib import db

DEFAULT_INDEX_DB = Path(db.DATA_DIR) / "heat_index.db"


def index_path(index_db=None) -> Path:
    return Path(index_db or os.getenv("ANIHEAT_INDEX_DB") or DEFAULT_INDEX_DB)


def season_key(value: str) -> str:
    """库内用 YYYY-MM，兼容目录中的中文季度和文件名格式。"""
    match = re.fullmatch(r"(\d{4})(?:[-_/]|年)(0?[147]|10)月?", str(value).strip())
    if match:
        return f"{match[1]}-{int(match[2]):02d}"
    return value


SCHEMA = """
CREATE TABLE IF NOT EXISTS season_board (
    board_id INTEGER PRIMARY KEY,
    season TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    source_file TEXT,
    is_current INTEGER NOT NULL DEFAULT 1,
    anime_count INTEGER NOT NULL DEFAULT 0,
    male_count INTEGER NOT NULL DEFAULT 0,
    female_count INTEGER NOT NULL DEFAULT 0,
    indexed_at TEXT NOT NULL,
    UNIQUE(season, source_hash)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_board_current ON season_board(season) WHERE is_current = 1;

CREATE TABLE IF NOT EXISTS season_anime_rank (
    board_id INT NOT NULL REFERENCES season_board(board_id),
    rank INT NOT NULL,
    bgm_id INT,
    ip_id TEXT,
    title_raw TEXT NOT NULL,
    score INT NOT NULL,
    season_pct REAL NOT NULL,
    match_status TEXT NOT NULL DEFAULT 'exact',
    PRIMARY KEY(board_id, rank)
);
CREATE INDEX IF NOT EXISTS ix_anime_bgm ON season_anime_rank(bgm_id);
CREATE INDEX IF NOT EXISTS ix_anime_ip ON season_anime_rank(ip_id);
CREATE INDEX IF NOT EXISTS ix_anime_score ON season_anime_rank(board_id, score DESC);

CREATE TABLE IF NOT EXISTS season_char_rank (
    board_id INT NOT NULL REFERENCES season_board(board_id),
    gender TEXT NOT NULL CHECK(gender IN ('M','F')),
    rank INT NOT NULL,
    char_id INT,
    bgm_id INT,
    ip_id TEXT,
    char_raw TEXT NOT NULL,
    anime_raw TEXT NOT NULL,
    score INT NOT NULL,
    season_pct REAL NOT NULL,
    match_status TEXT NOT NULL DEFAULT 'unresolved',
    PRIMARY KEY(board_id, gender, rank)
);
CREATE INDEX IF NOT EXISTS ix_char_id ON season_char_rank(char_id);
CREATE INDEX IF NOT EXISTS ix_char_raw ON season_char_rank(char_raw);
CREATE INDEX IF NOT EXISTS ix_char_bgm ON season_char_rank(bgm_id);
CREATE INDEX IF NOT EXISTS ix_char_ip ON season_char_rank(ip_id);

CREATE TABLE IF NOT EXISTS curve_snapshot (
    as_of TEXT NOT NULL,
    model_version TEXT NOT NULL,
    bgm_id INT NOT NULL,
    ip_id TEXT,
    p_total REAL NOT NULL,
    p_remain REAL,
    p_next_30 REAL,
    p_next_90 REAL,
    window_start TEXT,
    window_end TEXT,
    window_prob REAL,
    announced INT NOT NULL,
    announce_date TEXT,
    status TEXT,
    PRIMARY KEY(as_of, model_version, bgm_id)
);
CREATE INDEX IF NOT EXISTS ix_curve_bgm ON curve_snapshot(bgm_id);
CREATE INDEX IF NOT EXISTS ix_curve_window
    ON curve_snapshot(as_of, model_version, announced, window_prob DESC);

CREATE VIEW IF NOT EXISTS current_anime_rank AS
    SELECT b.season, b.captured_at, r.*
    FROM season_board b JOIN season_anime_rank r USING(board_id) WHERE b.is_current=1;
CREATE VIEW IF NOT EXISTS current_char_rank AS
    SELECT b.season, b.captured_at, r.*
    FROM season_board b JOIN season_char_rank r USING(board_id) WHERE b.is_current=1;
"""


def _configure(con):
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=5000")
    con.execute("PRAGMA foreign_keys=ON")


@contextmanager
def read_only(index_db=None):
    path = index_path(index_db).resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as con:
        _configure(con)
        con.execute("BEGIN")
        yield con


@contextmanager
def read_write(index_db=None):
    path = db.ensure_parent(index_path(index_db))
    with closing(sqlite3.connect(path)) as con:
        _configure(con)
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        with con:
            yield con


def init_schema(index_db=None):
    with read_write(index_db):
        pass
