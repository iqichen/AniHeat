import logging

from .shared import repo
from .echo import service


def rebuild(*, startup=False):
    result = {}
    try:
        # 季榜在发布时已写入主库，重建只汇总当前榜单。
        result["heat"] = dict(imported=0, seasons=repo.list_seasons())
    except Exception:
        if not startup:
            raise
        logging.exception("启动时读取季度榜单失败")
    # Refresh status only. AniEcho controls publication.
    if not startup:
        result["curve"] = service.status()
    return result
