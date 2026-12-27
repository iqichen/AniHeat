from __future__ import annotations

import json
import re
from functools import lru_cache, wraps
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import JSONResponse, Response

from backend.heat_index.repository import HeatIndexRepository, file_stamp
from anidb import HEAT, ECHO
from backend.lib import common, db, timeutil

ROOT = Path(common.app_dir())
repo = HeatIndexRepository(db_path=db.ANIME_DB)


@lru_cache(maxsize=512)
def _camel_key(key: str) -> str:
    # A board repeats the same small vocabulary of keys across rows and videos.
    return re.sub(r"_([a-z0-9])", lambda m: m[1].upper(), key)


def camel(value):
    if isinstance(value, dict):
        return {_camel_key(str(k)): camel(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [camel(v) for v in value]
    return value


class ApiResponse(JSONResponse):
    def render(self, content):
        return super().render(camel(content))


def published_board(view):
    """仅缓存公开榜单的不可变 JSON。发布、WAL 提交和名单修改都会换键。"""
    @lru_cache(maxsize=16)
    def render(version, args, kwargs):
        return ApiResponse(view(*args, **dict(kwargs))).body

    @wraps(view)
    def serve(*args, **kwargs):
        path = repo.db_path
        version = (path, *(file_stamp(file) for item in (path, HEAT, ECHO)
                          for file in (item, f"{item}-wal")), file_stamp(db.TUNING_JSON),
                   timeutil.today_str())
        body = render(version, args, tuple(sorted(kwargs.items())))
        return Response(body, media_type="application/json")

    return serve


def fail(status, code, message, headers=None):
    raise HTTPException(status, {"code": code, "message": message}, headers=headers)


def season_key(value):
    match = re.fullmatch(r"([0-9]{4})(?:-(01|04|07|10)|年(0?[147]|10)月)", value.strip())
    if not match:
        fail(400, "invalid_season", "季度格式无效")
    return f"{match[1]}-{int(match[2] or match[3]):02d}"


def label(value):
    key = season_key(value)
    return f"{key[:4]}年{int(key[5:])}月"


def current():
    year, month = common.infer_current_season()
    return f"{year}-{month:02d}"


def database(path):
    return db.read_only(path, timeout=15, rows=True)


def record(row):
    item = dict(row)
    for field in ("tags", "aliases", "streaming"):
        if isinstance(item.get(field), str):
            try:
                item[field] = json.loads(item[field])
            except ValueError:
                item[field] = [item[field]] if item[field] else []
    if item.get("status") == "completed" and "p_total" in item:
        item.update(p_total=None, p_remain=None, p_next_30=None, p_next_90=None,
                    window_prob=None, window_start=None, window_end=None)
    if item.get("announced") is not None:
        item["announced"] = bool(item["announced"])
    return item


def stats():
    meta = repo.get_latest_curve_meta()
    with database(repo.db_path) as con:
        anime, chars = con.execute('SELECT (SELECT count(*) FROM anime), '
                                   '(SELECT count(*) FROM "character")').fetchone()
        count = con.execute("SELECT count(*) FROM curve_snapshot WHERE as_of=? AND model_version=?",
                            meta).fetchone()[0] if meta else 0
    return dict(animeCount=anime, characterCount=chars, seasonCount=len(repo.list_seasons()),
                modelCount=count)
