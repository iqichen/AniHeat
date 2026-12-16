import logging

from .shared import repo
from kizashi.inference.service import service


def rebuild(*, startup=False):
    result = {}
    try:
        # 季榜在发布时已写入主库，重建只汇总当前榜单。
        result["heat"] = dict(imported=0, seasons=repo.list_seasons())
    except Exception:
        if not startup:
            raise
        logging.exception("启动时读取季度榜单失败")
    # The watcher owns startup. Manual rebuilds serialize with that same publisher.
    if not startup:
        result["curve"] = service.check(force=True)
    return result
