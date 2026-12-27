"""公共路径（项目根、data、cache、库文件）和 SQLite 连接。ANIHEAT_ANIME_DB：测试用库副本。
"""
from __future__ import annotations


# ===== app_paths：公共路径。ANIHEAT_ANIME_DB：测试用库副本，设了以后网站、跑榜、热度写回、续作曲线都读写这一份。
import os
from pathlib import Path

from backend.db_v2.scope import apply_scope
from backend.db_v2.v2_schema import open_v2
from backend.version import DB_SCHEMA_VERSION
from anidb import CATALOG

APP_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 项目根目录
DATA_DIR = os.path.join(APP_DIR, "data")
CACHE_DIR = os.path.join(APP_DIR, "cache")
LOG_DIR = os.path.join(CACHE_DIR, "logs")
WEB_DB = os.environ.get("ANIHEAT_WEB_DB") or os.path.join(DATA_DIR, "web.db")  # 网站运行数据：事件、访问统计、日表
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
ANIME_DB = os.environ.get("ANIHEAT_ANIME_DB") or str(CATALOG)
SETTLED_JSON = os.environ.get("ANIHEAT_SETTLED_JSON") or os.path.join(DATA_DIR, "settled.json")  # 不常改：热度口径


def ensure_parent(path) -> str:
    """写文件前确保上级目录存在（全新检出时 cache/ 子目录可能还没有）。返回原路径。"""
    parent = os.path.dirname(os.path.abspath(str(path)))
    os.makedirs(parent, exist_ok=True)
    return path


TUNING_JSON = os.environ.get("ANIHEAT_TUNING_JSON") or os.path.join(DATA_DIR, "tuning.json")  # 常改：屏蔽词与下架标记


# ===== db：anime.db 连接的唯一入口：只读用 read_only()。都是上下文管理器，用完自动关。
import contextlib
import sqlite3
from typing import Iterator


def is_v2(con: sqlite3.Connection) -> bool:
    if not con.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='schema_meta'").fetchone():
        return False
    row = con.execute("SELECT value FROM main.schema_meta WHERE key='schema_version'").fetchone()
    return row is not None and str(row[0]) == str(DB_SCHEMA_VERSION)


@contextlib.contextmanager
def read_only(path: str = ANIME_DB, timeout: float = 5, rows: bool = False) -> Iterator[sqlite3.Connection]:
    """只读连接。rows=True 时结果行可按列名取（sqlite3.Row）。库文件不在时抛 FileNotFoundError。"""
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    with open_v2(path, readonly=True, timeout=timeout) as con:
        if Path(path).resolve() == CATALOG:
            apply_scope(con)
        if not rows:
            con.row_factory = None
        yield con


def query(sql: str, args: tuple = (), path: str = ANIME_DB, rows: bool = True) -> list:
    """只读查一次；库不在时返回空列表。"""
    try:
        with read_only(path, rows=rows) as con:
            return con.execute(sql, args).fetchall()
    except FileNotFoundError:
        return []


# 独立的匿名流量库，部署时保留。
TRAFFIC_DB = os.environ.get("ANIHEAT_TRAFFIC_DB") or os.path.join(DATA_DIR, "traffic.db")
TRAFFIC_SCHEMA = """
CREATE TABLE IF NOT EXISTS page_view (
  id INTEGER PRIMARY KEY,
  at INTEGER NOT NULL, day TEXT NOT NULL, visitor TEXT NOT NULL, session TEXT NOT NULL,
  page TEXT NOT NULL, season TEXT, bgm_id INTEGER, source TEXT NOT NULL, device TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_view_visitor ON page_view(visitor, at DESC, id DESC);
CREATE INDEX IF NOT EXISTS ix_view_day ON page_view(day);
CREATE INDEX IF NOT EXISTS ix_view_at ON page_view(at);
"""


def traffic():
    """Independent persistent analytics database. Never shipped in application snapshots."""
    os.makedirs(os.path.dirname(TRAFFIC_DB), exist_ok=True)
    con = sqlite3.connect(TRAFFIC_DB, isolation_level=None)
    try:
        if con.execute("PRAGMA user_version").fetchone()[0] < 2:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript("BEGIN IMMEDIATE;\n" + TRAFFIC_SCHEMA)
            if con.execute("PRAGMA user_version").fetchone()[0] < 2:
                con.execute("ALTER TABLE page_view ADD COLUMN char_id INTEGER")
                con.execute("ALTER TABLE page_view ADD COLUMN counted INTEGER NOT NULL DEFAULT 1")
                # Replay in visitor/time order. Repeats do not extend the 30-minute window.
                last = {}
                previous = None
                for rid, visitor, stamp, season, page, bid in con.execute(
                    "SELECT id,visitor,at,season,page,bgm_id FROM page_view ORDER BY visitor,at,id"
                ):
                    if visitor != previous:
                        last.clear()
                        previous = visitor
                    key = (season, None if season else page, bid)
                    if key in last and stamp - last[key] < 1800:
                        con.execute("UPDATE page_view SET counted=0 WHERE id=?", (rid,))
                    else:
                        last[key] = stamp
                con.execute("PRAGMA user_version=2")
            con.commit()
        return con
    except Exception:
        con.close()
        raise


WEB_SCHEMA = """
CREATE TABLE IF NOT EXISTS event (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  time TEXT NOT NULL,          -- 北京时间 ISO
  kind TEXT NOT NULL,          -- start / stop / restart_unexpected / thread_crash ...
  summary TEXT,
  extra TEXT                   -- 其余字段 JSON（pid、error、trace...）
);
CREATE INDEX IF NOT EXISTS idx_event_time ON event(time);
CREATE TABLE IF NOT EXISTS daily (
  day TEXT NOT NULL,           -- 北京时间 YYYY-MM-DD
  kind TEXT NOT NULL,          -- visit（PV）/ curve_export / generate / save / curve_open
  key TEXT NOT NULL DEFAULT '',-- 季度或 bgm_id；总数类为空串
  name TEXT,                   -- curve_open 的番名
  n INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, kind, key)
);
"""
_web_ready = False


def web(timeout: float = 5) -> sqlite3.Connection:
    """web.db 读写连接（autocommit）；第一次用时建表。调用方自己 close。"""
    global _web_ready
    os.makedirs(os.path.dirname(WEB_DB), exist_ok=True)
    con = sqlite3.connect(WEB_DB, timeout=timeout, isolation_level=None)
    con.execute("PRAGMA foreign_keys=ON")
    con.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
    if not _web_ready:
        con.executescript(WEB_SCHEMA)
        con.execute("PRAGMA journal_mode=WAL")
        _web_ready = True
    return con


def bump_daily(con: sqlite3.Connection, day: str, kind: str, key: str = "", name: str | None = None, n: int = 1) -> None:
    con.execute("INSERT INTO daily(day, kind, key, name, n) VALUES (?,?,?,?,?) "
                "ON CONFLICT(day, kind, key) DO UPDATE SET n = n + excluded.n, name = coalesce(excluded.name, name)",
                (day, kind, key, name or None, n))
