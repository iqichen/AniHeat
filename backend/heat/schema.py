"""热度模块只在显式初始化或首次写新库时建表。"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.lib import db


def _path(db_path, index_db):
    return Path(db_path or index_db or db.ANIME_DB)


def init_v2_schema(db_path=None, *, index_db=None) -> None:
    path = _path(db_path, index_db)
    if path.is_file() and path.stat().st_size:
        with open_v2(path, readonly=True) as con:
            if not db.is_v2(con) and con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise ValueError(f"请先迁移至单库 V2，拒绝在旧库初始化热度表: {path}")
    init_v2_db(path)


@contextmanager
def read_write(db_path=None, *, index_db=None):
    path = _path(db_path, index_db)
    if not path.exists() or not path.stat().st_size:
        init_v2_schema(path)
    else:
        with open_v2(path, readonly=True) as check:
            if not db.is_v2(check):
                raise ValueError(f"热度写入需要单库 V2: {path}")
    with open_v2(path) as con:
        yield con


@contextmanager
def read_only(db_path=None, *, index_db=None):
    with open_v2(_path(db_path, index_db), readonly=True) as con:
        con.execute("BEGIN")
        yield con
