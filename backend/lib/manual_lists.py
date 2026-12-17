"""管理目录和榜单使用的下架标记，按文件修改时间重读。"""
from __future__ import annotations

import json
import os
import threading

from backend.lib.config import BAN_LABEL_BLOCKED, BAN_LABEL_TAKEDOWN
from backend.lib.db import TUNING_JSON

_mu = threading.Lock()
_cache: tuple[int, dict[int, str]] | None = None


def bans() -> dict[int, str]:
    global _cache
    stamp = os.stat(TUNING_JSON).st_mtime_ns
    with _mu:
        if _cache is None or _cache[0] != stamp:
            with open(TUNING_JSON, encoding="utf-8-sig") as src:
                doc = json.load(src)
            soft = _ban_ids(doc["ban_takedown"]["items"])
            hard = _ban_ids(doc["ban_blocked"]["items"])
            if soft & hard:
                raise ValueError(f"下架与屏蔽名单重复 {sorted(soft & hard)}")
            _cache = stamp, {**dict.fromkeys(soft, "soft"), **dict.fromkeys(hard, "hard")}
        return _cache[1]


def ban_label(status: str | None) -> str:
    return {"soft": BAN_LABEL_TAKEDOWN, "hard": BAN_LABEL_BLOCKED}.get(status, "")


def _ban_ids(items) -> set[int]:
    """视频下架 / 搜索词屏蔽：{作品名: [bgm_id, ...]}。"""
    if not isinstance(items, dict):
        raise ValueError("屏蔽表应是 {作品名: [bgm_id, ...]}")
    found: list[int] = []
    for ids in items.values():
        if not isinstance(ids, list):
            raise ValueError("屏蔽表的值应是 bgm_id 列表")
        found.extend(int(x) for x in ids)
    dup = sorted({x for x in found if found.count(x) > 1})
    if dup:
        raise ValueError(f"屏蔽表里重复的 bgm_id：{dup}")
    return set(found)


def ban_status(bgm_id) -> str:
    """按番剧查屏蔽档位：none / soft（视频下架）/ hard（搜索词屏蔽）。没标为 none。"""
    try:
        return bans().get(int(bgm_id), "none")
    except (TypeError, ValueError):
        return "none"
