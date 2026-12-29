"""热度模块只在显式初始化或首次写新库时建表。"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.lib import db


def _path(db_path):
    return Path(db_path or db.ANIME_DB)


def init_v2_schema(db_path=None) -> None:
    path = _path(db_path)
    if path.is_file() and path.stat().st_size:
        with open_v2(path, readonly=True) as con:
            if not db.is_v2(con) and con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise ValueError(f"底层存储版本不兼容，拒绝初始化热度表: {path}")
    init_v2_db(path)


@contextmanager
def read_write(db_path=None):
    path = _path(db_path)
    if not path.exists() or not path.stat().st_size:
        init_v2_schema(path)
    else:
        with open_v2(path, readonly=True) as check:
            if not db.is_v2(check):
                raise ValueError(f"热度写入需要 V2 存储格式: {path}")
    with open_v2(path) as con:
        yield con


@contextmanager
def read_only(db_path=None):
    with db.read_only(_path(db_path), rows=True) as con:
        con.execute("BEGIN")
        yield con


@contextmanager
def ranking_inputs(db_path=None):
    """Only explicitly included entities participate in matching and scoring."""
    with open_v2(_path(db_path), readonly=True, scope="ranking") as con:
        con.execute("BEGIN")
        yield con
