"""公共路径（项目根、data、cache、库文件）和 SQLite 连接。FJ_ANIME_DB：测试用库副本。
"""
from __future__ import annotations


# ===== app_paths：公共路径。FJ_ANIME_DB：测试用库副本，设了以后网站、跑榜、热度写回、续作曲线都读写这一份。
import ipaddress
import json
import os

from backend.version import DB_SCHEMA_VERSION

APP_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 项目根目录
DATA_DIR = os.path.join(APP_DIR, "data")
CACHE_DIR = os.path.join(APP_DIR, "cache")
LOG_DIR = os.path.join(CACHE_DIR, "logs")
WEB_DB = os.environ.get("FJ_WEB_DB") or os.path.join(DATA_DIR, "web.db")  # 网站运行数据：事件、访问统计、日表
ALIAS_LOG_DB = os.environ.get("FJ_ALIAS_LOG_DB") or os.path.join(DATA_DIR, "alias_log.db")  # 常用名增删记录
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
ANIME_DB = os.environ.get("FJ_ANIME_DB") or os.path.join(DATA_DIR, "anime.db")
SETTLED_JSON = os.environ.get("FJ_SETTLED_JSON") or os.path.join(DATA_DIR, "settled.json")  # 不常改：热度口径、台词禁入


def ensure_parent(path) -> str:
    """写文件前确保上级目录存在（全新检出时 cache/ 子目录可能还没有）。返回原路径。"""
    parent = os.path.dirname(os.path.abspath(str(path)))
    os.makedirs(parent, exist_ok=True)
    return path


TUNING_JSON = os.environ.get("FJ_TUNING_JSON") or os.path.join(DATA_DIR, "tuning.json")  # 常改：灰名单、屏蔽词、彩蛋角色


# ===== db：anime.db 连接的唯一入口：只读用 read_only()。都是上下文管理器，用完自动关。
import contextlib
import sqlite3
from typing import Iterator


def is_v2(con: sqlite3.Connection) -> bool:
    if not con.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='schema_meta'").fetchone():
        return False
    row = con.execute("SELECT value FROM main.schema_meta WHERE key='schema_version'").fetchone()
    return row is not None and str(row[0]) == str(DB_SCHEMA_VERSION)


def _attach_v2_compat(con: sqlite3.Connection, anime_path: str) -> None:
    """旧双库过渡格式（有 sequel_label 无 model_train），自动挂载 heat_index 并建 TEMP VIEW 兼容旧只读 SQL。"""
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "sequel_label" not in tables or "model_train" in tables:
        return
    idx = os.environ.get("ANIHEAT_INDEX_DB")
    if not idx or not os.path.isfile(idx):
        folder = os.path.dirname(os.path.abspath(anime_path))
        base = os.path.basename(anime_path)
        cand = "heat_index_v2.db" if "v2" in base else "heat_index.db"
        idx = os.path.join(folder, cand)
    if not os.path.isfile(idx):
        return
    from pathlib import Path
    from backend.db_v2.schema import _views, ro_uri
    con.execute("ATTACH DATABASE ? AS hist", (ro_uri(Path(idx)),))
    _views(con)
    con.execute("CREATE TEMP VIEW ip AS SELECT * FROM ip_compat")
    con.execute("CREATE TEMP VIEW anime AS SELECT * FROM anime_compat")


@contextlib.contextmanager
def read_only(path: str = ANIME_DB, timeout: float = 30, rows: bool = False) -> Iterator[sqlite3.Connection]:
    """只读连接。rows=True 时结果行可按列名取（sqlite3.Row）。库文件不在时抛 FileNotFoundError。"""
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=timeout)
    try:
        if is_v2(con):
            con.execute("PRAGMA foreign_keys = ON")
        else:
            _attach_v2_compat(con, path)
        if rows:
            con.row_factory = sqlite3.Row
        yield con
    finally:
        con.close()




def query(sql: str, args: tuple = (), path: str = ANIME_DB, rows: bool = True) -> list:
    """只读查一次；库不在时返回空列表。"""
    try:
        with read_only(path, rows=rows) as con:
            return con.execute(sql, args).fetchall()
    except FileNotFoundError:
        return []


# ===== web.db：网站运行数据（监控事件、访问统计原始行、按北京时间的日计数）
WEB_SCHEMA = """
CREATE TABLE IF NOT EXISTS event (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  time TEXT NOT NULL,          -- 北京时间 ISO
  kind TEXT NOT NULL,          -- start / stop / restart_unexpected / thread_crash ...
  summary TEXT,
  extra TEXT                   -- 其余字段 JSON（pid、error、trace...）
);
CREATE INDEX IF NOT EXISTS idx_event_time ON event(time);
CREATE TABLE IF NOT EXISTS visitor (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  vid TEXT NOT NULL DEFAULT '',-- 浏览器访客号，没有就是空串
  ip TEXT NOT NULL DEFAULT '', country TEXT,
  device TEXT NOT NULL DEFAULT '', os TEXT NOT NULL DEFAULT '',
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  admin INTEGER NOT NULL DEFAULT 0, -- 1 = 站长自己（data/admins.json 里的设备号或网段）
  UNIQUE (vid, ip, device, os) -- IP 或设备变了就新起一行
);
CREATE TABLE IF NOT EXISTS stat (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  time TEXT NOT NULL,
  kind TEXT NOT NULL,          -- page_view / generate / save / curve_open / curve_export / talk_post / talk_roll / talk_reroll / talk_delete
  visitor_id INTEGER REFERENCES visitor(id),
  extra TEXT                   -- 其余字段 JSON（season、bgm_id、name、post_id、char_id...）
);
CREATE INDEX IF NOT EXISTS idx_stat_time ON stat(time);
CREATE INDEX IF NOT EXISTS idx_stat_kind ON stat(kind, time);
CREATE INDEX IF NOT EXISTS idx_stat_visitor ON stat(visitor_id);
CREATE TABLE IF NOT EXISTS song (       -- 背景音乐偏好，只存累计
  title TEXT PRIMARY KEY,      -- 歌名（文件名去掉 .mp3）
  plays INTEGER NOT NULL DEFAULT 0,      -- 听歌次数：开始播放过的都算
  skips INTEGER NOT NULL DEFAULT 0,      -- 切歌次数：没播完就切走（记在被切走的这首）
  progress_sum REAL NOT NULL DEFAULT 0,  -- 每次听到的进度（0~1）之和；平均进度 = progress_sum / plays
  last_time TEXT
);
CREATE TABLE IF NOT EXISTS daily (
  day TEXT NOT NULL,           -- 北京时间 YYYY-MM-DD
  kind TEXT NOT NULL,          -- visit（PV）/ curve_export / generate / save / curve_open / talk_post / song_play / song_skip（key=歌名）
  key TEXT NOT NULL DEFAULT '',-- 季度或 bgm_id；总数类为空串
  name TEXT,                   -- curve_open 的番名
  n INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, kind, key)
);
"""
_web_ready = False


def web(timeout: float = 10) -> sqlite3.Connection:
    """web.db 读写连接（autocommit）；第一次用时建表。调用方自己 close。"""
    global _web_ready
    os.makedirs(os.path.dirname(WEB_DB), exist_ok=True)
    con = sqlite3.connect(WEB_DB, timeout=timeout, isolation_level=None)
    if not _web_ready:
        con.executescript(WEB_SCHEMA)
        _refresh_admin(con)
        con.execute("PRAGMA journal_mode=WAL")
        _web_ready = True
    return con


ADMINS_FILE = os.path.join(DATA_DIR, "admins.json")
_admins: tuple[float, frozenset, tuple] | None = None


def _load_admins() -> tuple[frozenset, tuple]:
    """读 data/admins.json（文件变了自动重读）。没有或坏了就当没有站长。"""
    global _admins
    try:
        mtime = os.stat(ADMINS_FILE).st_mtime
    except OSError:
        return frozenset(), ()
    if _admins is None or _admins[0] != mtime:
        try:
            with open(ADMINS_FILE, encoding="utf-8") as fh:
                cfg = json.load(fh)
            nets = tuple(ipaddress.ip_network(p, strict=False) for p in cfg.get("ip_prefixes") or ())
            _admins = (mtime, frozenset(cfg.get("vids") or ()), nets)
        except (OSError, ValueError) as err:
            print(f"[admins] 读不了 {ADMINS_FILE}: {err}", flush=True)
            _admins = (mtime, frozenset(), ())
    return _admins[1], _admins[2]


def is_admin(vid, ip) -> int:
    vids, nets = _load_admins()
    if vid and vid in vids:
        return 1
    try:
        addr = ipaddress.ip_address(ip or "")
    except ValueError:
        return 0
    return int(any(addr.version == n.version and addr in n for n in nets))


def _refresh_admin(con: sqlite3.Connection) -> None:
    """按当前站长名单重算全部访客的 admin 标记（名单改了重启即生效）。"""
    rows = con.execute("SELECT id, vid, ip, admin FROM visitor").fetchall()
    fix = [(is_admin(v, ip), i) for i, v, ip, a in rows if is_admin(v, ip) != a]
    if fix:
        con.execute("BEGIN")
        con.executemany("UPDATE visitor SET admin=? WHERE id=?", fix)
        con.execute("COMMIT")


def _admin_visitor_id(con: sqlite3.Connection, vid: str, ip, country, device, os_name, time: str) -> int:
    """站长设备（vid 在 admins.json）：一台设备只占一行，不按 IP 分。换了 IP 就改这一行的 ip / 设备 / last_seen。
    同 IP、同设备、vid 为空、10 分钟内的行（第一次打开页面时 cookie 还没有访客号）并进来。"""
    found = con.execute("SELECT id FROM visitor WHERE vid=? ORDER BY last_seen DESC, id DESC", (vid,)).fetchall()
    if not found:
        row = con.execute("INSERT INTO visitor(vid, ip, country, device, os, first_seen, last_seen, admin) "
                          "VALUES (?,?,?,?,?,?,?,1) RETURNING id",
                          (vid, ip or "", country or "", device or "", os_name or "", time, time)).fetchone()
        keep, extra = int(row[0]), []
    else:
        keep = int(found[0][0])
        extra = [int(r[0]) for r in found[1:]]   # 以前按 IP 分出来的旧行，顺手并掉
    others = con.execute("SELECT id FROM visitor WHERE vid='' AND ip=? AND device=? AND os=? AND first_seen >= "
                         "strftime('%Y-%m-%dT%H:%M:%S', ?, '-10 minutes') || substr(?, 20)",
                         (ip or "", device or "", os_name or "", time[:19], time)).fetchall()
    for old in extra + [int(r[0]) for r in others if int(r[0]) != keep]:
        con.execute("UPDATE stat SET visitor_id=? WHERE visitor_id=?", (keep, old))
        con.execute("UPDATE visitor SET first_seen = min(first_seen, (SELECT first_seen FROM visitor WHERE id=?)), "
                    "last_seen = max(last_seen, (SELECT last_seen FROM visitor WHERE id=?)) WHERE id=?", (old, old, keep))
        con.execute("DELETE FROM visitor WHERE id=?", (old,))
    con.execute("UPDATE visitor SET ip=?, device=?, os=?, country=coalesce(nullif(?, ''), country), "
                "last_seen=max(last_seen, ?), admin=1 WHERE id=?",
                (ip or "", device or "", os_name or "", country or "", time, keep))
    return keep


def visitor_id(con: sqlite3.Connection, vid, ip, country, device, os_name, time: str) -> int:
    """找到（或新建）这个访客那一行，顺手更新 last_seen，返回 id。站长设备按 vid 一行（_admin_visitor_id）。"""
    if vid and vid in _load_admins()[0]:
        return _admin_visitor_id(con, vid, ip, country, device, os_name, time)
    key = (vid or "", ip or "", device or "", os_name or "")
    row = con.execute("INSERT INTO visitor(vid, ip, country, device, os, first_seen, last_seen, admin) VALUES (?,?,?,?,?,?,?,?) "
                      "ON CONFLICT(vid, ip, device, os) DO UPDATE SET last_seen = max(last_seen, excluded.last_seen), "
                      "country = coalesce(nullif(excluded.country, ''), country), admin = excluded.admin RETURNING id",
                      key[:2] + (country or "",) + key[2:] + (time, time, is_admin(key[0], key[1]))).fetchone()
    return int(row[0])


def bump_daily(con: sqlite3.Connection, day: str, kind: str, key: str = "", name: str | None = None, n: int = 1) -> None:
    con.execute("INSERT INTO daily(day, kind, key, name, n) VALUES (?,?,?,?,?) "
                "ON CONFLICT(day, kind, key) DO UPDATE SET n = n + excluded.n, name = coalesce(excluded.name, name)",
                (day, kind, key, name or None, n))
