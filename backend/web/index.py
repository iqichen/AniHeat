import logging

from backend.heat_index import importer

from .shared import repo
from .windows import sync_curve_snapshots


def rebuild(*, startup=False):
    result = {}
    try:
        result["heat"] = importer.import_all_seasons(index_db=repo.index_db, anime_db=repo.anime_db)
    except Exception:
        if not startup:
            raise
        logging.exception("启动时同步季度榜单失败")
    try:
        result["curve"] = sync_curve_snapshots(repo)
    except Exception:
        if not startup:
            raise
        logging.exception("启动时同步曲线快照失败")
    return result
