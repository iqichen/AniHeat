"""AniHeat sessions join the shared facts with published product data."""
from contextlib import contextmanager
from pathlib import Path
from anidb import CATALOG, open_catalog
from anidb.db_v2.v2_schema import init_v2_db as init_legacy, open_v2 as legacy, season_key
from .catalog import bind_catalog, is_v3
from .scope import apply_scope


@contextmanager
def open_v2(path, readonly=False, *, timeout=5, scope=None):
    """Only the configured catalog can attach product files, independent of reader version."""
    if scope not in (None, "public", "ranking") or (scope is not None and not readonly):
        raise ValueError("收录范围只适用于公开查询或参榜输入的只读连接")
    split = Path(path).resolve() == CATALOG
    if split:
        session = open_catalog(path, write=not readonly, heat=True,
                               echo=readonly and scope != "ranking", timeout=timeout)
    else:
        session = legacy(path, readonly=readonly, timeout=timeout)
    with session as con:
        if readonly:
            if split and scope is not None:
                apply_scope(con, ranking_inputs=scope == "ranking")
            else:
                bind_catalog(con)
            con.execute("PRAGMA query_only=ON")
        yield con


def init_v2_db(path):
    if Path(path).resolve() != CATALOG:
        if Path(path).is_file():
            with legacy(path, readonly=True) as con:
                catalog = is_v3(con)
            if catalog:
                # Never create legacy tables in an unconfigured AniDB copy.
                return _check_catalog(path)
        return init_legacy(path)
    _check_catalog(path)


def _check_catalog(path):
    with open_v2(path, readonly=True) as con:
        for table in ("anime", "character", "ip", "appearance", "alias", "sequel_label",
                      "anime_source", "source_work", "ranking_run", "ranking_entry", "curve_snapshot"):
            con.execute(f"SELECT 1 FROM {table} LIMIT 0")
        if is_v3(con):
            con.execute("SELECT anime_id,char_id,language,bgm_person_id FROM voice_credit LIMIT 0")
