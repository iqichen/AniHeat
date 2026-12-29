"""Bind AniDB's read contract to AniHeat's existing SQL vocabulary, per connection."""
from __future__ import annotations

import sqlite3


# The public profile used to expose the base anime fields. Keep its shape even
# though catalog_anime also contains training features and display translations.
_ANIME = """anime_id ip_id ip_order is_split_cour is_ongoing bgm_id mal_id anilist_id
            bili_season_id name_cn name_jp name_en cover_url season start_date end_date
            episodes type airing_status studio tags streaming source_type_override
            broadcast_slot broadcast_day tv_station_count director updated_at is_sensitive
            adapted_complete adapted_volumes"""
_SHARED = ("ip", "anime", "character")
_RELATED = ("appearance", "voice_credit", "alias", "sequel_label", "anime_source", "source_work")


def is_v3(con: sqlite3.Connection) -> bool:
    """An advertised but broken or newer contract must never silently use V2 SQL."""
    markers = {r[0] for r in con.execute("""
        SELECT name FROM main.sqlite_schema WHERE name IN ('catalog_revision','catalog_anime')
    """)}
    if not markers:
        return False
    if len(markers) != 2:
        raise ValueError("AniDB 读取契约不完整")
    from anidb.catalog import VERSION, require_v3

    if VERSION != 3:
        raise ValueError(f"不支持的 AniDB 读取接口版本 {VERSION}")
    require_v3(con)
    return True


def projection(table: str, v3: bool) -> str:
    if not v3:
        return f"SELECT item.* FROM main.{table} item"
    from anidb.catalog.contract import PROJECTIONS

    name = "sequel" if table == "sequel_label" else table
    fields = _ANIME if name == "anime" else PROJECTIONS[name][1]
    columns = ",".join(f"item.{field}" for field in fields.split())
    return f"SELECT {columns} FROM main.catalog_{name} item"


def bind_catalog(con, *, scoped=False):
    """Only bind read sessions. Writers still address the underlying tables."""
    v3 = is_v3(con)
    if v3:
        # apply_scope supplies its own filtered projections for the three owners.
        for table in (_RELATED if scoped else _SHARED + _RELATED):
            con.execute(f"CREATE TEMP VIEW {table} AS {projection(table, v3)}")
    return v3


def resolve_ids(con, kind: str, platform: str, external_id: int) -> list[int]:
    """Identity only. Callers must still check product scope and character status."""
    if is_v3(con):
        from anidb.catalog import resolve

        return resolve(con, kind, platform, external_id)
    if type(external_id) is not int or external_id <= 0:
        raise ValueError("Expected positive external_id")
    fields = {
        "anime": ("anime_id", {"bgm": "bgm_id", "mal": "mal_id", "anilist": "anilist_id",
                               "bili_season": "bili_season_id"}),
        "character": ("char_id", {"bgm": "bgm_char_id", "anilist": "anilist_char_id"}),
    }
    if kind not in fields or platform not in fields[kind][1]:
        raise ValueError("Unknown identifier namespace")
    key, columns = fields[kind]
    return [r[0] for r in con.execute(
        f"SELECT {key} FROM main.{kind} WHERE {columns[platform]}=? ORDER BY {key}", (external_id,))]
