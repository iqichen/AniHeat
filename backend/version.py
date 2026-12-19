"""AniHeat 统一版本定义（Single Source of Truth）。"""
from __future__ import annotations

APP_VERSION = "2.9.1"   # 对外唯一需要关心的产品版本号
USER_AGENT = f"AniHeat/{APP_VERSION} (+https://github.com/iqichen/AniHeat)"
HEAT_ALGO = "heat-v4"   # B站热度计算口径（含召回、归属和计分）
DB_SCHEMA_VERSION = 2
