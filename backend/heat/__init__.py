"""AniHeat Engine · 番剧与角色热度计算。"""
from __future__ import annotations

from .client import BiliSearchClient
from .schema import init_v2_schema
from .scoring import score_season_pool
from .store import HeatStore

__all__ = ["HeatScheduler", "HeatEngine", "HeatStore", "AliasResolver", "BiliSearchClient",
           "score_season_pool", "init_v2_schema"]


def __getattr__(name: str):
    if name == "HeatScheduler":
        from .scheduler import HeatScheduler
        return HeatScheduler
    if name == "HeatEngine":
        from .engine import HeatEngine
        return HeatEngine
    if name == "AliasResolver":
        from .aliases import AliasResolver
        return AliasResolver
    raise AttributeError(name)
