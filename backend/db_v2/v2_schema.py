"""AniHeat sessions join the shared facts with published product data."""
from pathlib import Path
from anidb import CATALOG, open_catalog
from anidb.db_v2.v2_schema import init_v2_db as init_legacy, open_v2 as legacy, season_key


def open_v2(path, readonly=False, *, timeout=5):
    if Path(path).resolve() != CATALOG:
        return legacy(path, readonly=readonly, timeout=timeout)
    return open_catalog(path, write=not readonly, heat=True, echo=readonly, timeout=timeout)


def init_v2_db(path):
    if Path(path).resolve() != CATALOG:
        return init_legacy(path)
    with open_v2(path, readonly=True) as con:
        for table in ("anime", "character", "ranking_run", "ranking_entry", "curve_snapshot"):
            con.execute(f"SELECT 1 FROM {table} LIMIT 0")
