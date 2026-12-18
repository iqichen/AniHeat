"""AniHeat 统一版本定义（Single Source of Truth）。"""
from __future__ import annotations

APP_VERSION = "2.9.1"   # 对外唯一需要关心的产品版本号
USER_AGENT = f"AniHeat/{APP_VERSION} (+https://github.com/iqichen/AniHeat)"
HEAT_ALGO = "heat-v3"   # B站热度口径代号（仅在大改公式尺度时递增）
DB_SCHEMA_VERSION = 2
