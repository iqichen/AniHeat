"""季度上下文：一轮排行或一次查询用哪一季、是不是历史季度、"现在"定格在什么时候。

每次排行 / 读榜单 / 读目录都自己建一个 SeasonContext 往下传，进程里没有"当前选中的季度"。
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field

from backend.lib import timeutil

from backend.lib import common

_LABEL_RE = re.compile(r"(\d{4})年(\d+)月")


@dataclass(frozen=True)
class SeasonContext:
    year: int
    month: int                       # 档期月 1/4/7/10
    history: bool                    # 往季：时间窗 120–720 天（bili.anime_search_window）、不衰减、初筛精排都按播放量
    now: float = field(default_factory=time.time)   # 这一轮的"现在"，整轮不变

    @classmethod
    def from_label(cls, label: str, now: float | None = None) -> "SeasonContext":
        """「2026年7月」→ 上下文。写错了抛 ValueError（网页上就是"请先选择季度"）。"""
        match = _LABEL_RE.fullmatch(str(label or "").strip())
        if not match:
            raise ValueError("请先选择季度")
        return cls.of(int(match.group(1)), int(match.group(2)), now)

    @classmethod
    def of(cls, year: int, month: int, now: float | None = None) -> "SeasonContext":
        """正在播的这一季用当前规则，更早（或更晚）的季用历史规则。"""
        ts = time.time() if now is None else float(now)
        current = common.infer_current_season(timeutil.from_ts(ts))
        return cls(year, month, (year, month) != current, ts)

    # ---- 名字 ----
    @property
    def key(self) -> tuple[int, int]:
        return self.year, self.month

    @property
    def db_key(self) -> str:
        """库里的季度写法，例如 2025-07（anime.season）。"""
        return f"{self.year}-{self.month:02d}"

    @property
    def label(self) -> str:
        return f"{self.year}年{self.month}月"

    @property
    def tag(self) -> str:
        return f"{self.year}_{self.month:02d}"

    @property
    def stamp(self) -> str:
        """两位年份加档期月，例如 26年7月。"""
        return f"{str(self.year)[-2:]}年{self.month}月"

    # ---- 文件 ----
    @property
    def deep_heat_path(self) -> str:
        """这一季的精排榜单。只有一份，每次出榜覆盖。"""
        return os.path.join(common.cache_dir("heat"), f"deep_heat_{self.tag}.json")

    @property
    def report_path(self) -> str:
        """这一季的热度报告。每次覆盖。"""
        return os.path.join(common.cache_dir("reports"), f"热度报告_{self.stamp}.txt")

    @property
    def chart_title(self) -> str:
        if self.history:
            return f"bilibili {self.stamp}新番热度榜"
        return "bilibili 一周新番热度榜"
