"""一次算榜的进度（progress）和运行状态（RankRun）。
"""
from __future__ import annotations


# ===== progress：进度条和并发：网页上显示的阶段与百分比（每轮一个 Progress），带进度的 gather。
import asyncio
import threading


class Progress:
    """一轮排行的进度。排行线程写，/api/status 读，各轮互不相干。"""

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self.fraction = 0.0
        self.label = "准备中"
        self.done = 0

    def snapshot(self) -> dict:
        with self._mu:
            return {"fraction": self.fraction, "label": self.label}

    def begin(self, label: str) -> None:
        with self._mu:
            self.label = label
            self.done = 0

    def advance(self, start: float, span: float, total: int) -> None:
        with self._mu:
            self.done += 1
            self.fraction = min(0.99, start + span * self.done / max(total, 1))

    def set(self, fraction: float, label: str = "") -> None:
        with self._mu:
            self.fraction = min(1.0, max(0.0, fraction))
            if label:
                self.label = label


async def gather(coros):
    """一组任务一起等。有一个失败就取消其余的，避免空包或风控之后还在请求。"""
    tasks = [asyncio.ensure_future(coro) for coro in coros]
    if not tasks:
        return []
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


# ===== run_state：一轮排行自己的全部状态。每次 /api/rank 新建一个 RankRun，一路传给搜索、计分、排名、出报告。
from dataclasses import dataclass, field

from backend.rank.cast import RankBoard
from backend.lib.common import CommonNames
from backend.rank.season import SeasonContext


# 挖别名片段规则的屏蔽原因前缀，报告「建议增加 · 同ip角色简称」按它挑
FRAGMENT_REASON = "同ip角色简称"

@dataclass
class RankRun:
    season: SeasonContext
    rows: list[dict]                                   # 这一季目录（已套上网页改过的常用名），本轮私有副本
    included: set[str]                                 # 勾上的番（目录原名）
    common_names: CommonNames                          # 这一季的常用名表
    progress: Progress = field(default_factory=Progress)
    board: RankBoard = field(default_factory=RankBoard)
    fetcher: object = None                             # bili.BiliBiliFetcher，run_ranking 里建
    anime_keys: list[list[str]] = field(default_factory=list)   # 本季所有番的名字键，同视频挂几部番时均分热度
    deep_count: int = 0                                # 番剧精排几部；0 = config.DEEP_ANIME_COUNT（热度榜测试 选名单时放宽）
    deep_names: list[str] = field(default_factory=list)  # 这一轮真正进了番剧精排的番名
    restricted_cut: set[str] = field(default_factory=set)        # 初筛排不进前 RESTRICTED_TOP_N 的受限番剧：不精排、不上番剧榜
    restricted_off_board: set[str] = field(default_factory=set)  # 不在番剧榜上的受限番剧（判掉的 + 没勾选的）：名下角色只留角色榜前 N
    chars_from_deep: bool = False                      # 角色只精排 deep_names 里的番（热度榜测试 用；网站仍是勾上的番全精排）
    scope: str = "all"                                 # all / anime / char。热度榜测试 可只跑一边；网站始终 all
    save_board: bool = True                            # 写 cache/heat/deep_heat_{年}_{月}.json（网站榜单）；热度榜测试 选名单时不写
    char_picks: dict | None = None                     # {(bgm_id, char_id): (勾选, 别名)}。网站轮次总有（没提交就是全勾）；None 只出现在维护脚本直接建的轮次，只算勾上的番的角色
    only_char_ids: set[int] | None = None              # 只重算这些角色（maint/recompute_chars.py，scope=char）；None = 全部
    fast_terms: dict[str, str] | None = None           # 番名 → 胜出词（从这一季热度报告读，scope=char 拼接搜索用）；None = 用 IP 名
    write_report: bool = True                          # 写 cache/reports/热度报告；只重算部分角色时不写（会盖掉整季报告）

    # ---- 本轮搜索缓存与中间结果 ----
    page_cache: dict[tuple, list[dict]] = field(default_factory=dict)        # 搜索页缓存
    packet_open: dict[tuple, int] = field(default_factory=dict)              # 还没补上的空包
    page_count: dict[tuple, int] = field(default_factory=dict)               # 搜索词已知总页数
    inflight: dict[tuple, object] = field(default_factory=dict)              # 正在请求的页
    stats: dict = field(default_factory=dict)                                # 总览：请求数、开始时间等
    anime_alias_cands: dict[str, list[tuple[str, int, int]]] = field(default_factory=dict)
    generic_tags: set[str] = field(default_factory=set)                      # 多部番都常见的泛用 tag
    tag_global_banned: set[str] = field(default_factory=set)                 # 这一季整词挡掉的 tag：角色名、别名、番名、搜索词
    tag_pool_names: list = field(default_factory=list)                     # 屏蔽池角色 (角色 id, IP, 清洗后名字)：挖别名片段规则用
    tag_carry: dict[tuple[str, str], int] = field(default_factory=dict)    # (番名, 官名) → 带官名视频数，报告算片段规则占比
    tag_official_names: set[str] = field(default_factory=set)               # 其中的角色官名：照样挡，但不写进报告
    blocked_tags: dict[tuple[str, str], list[tuple[str, str, int]]] = field(default_factory=dict)
    anime_videos: dict[str, dict] = field(default_factory=dict)            # 番剧精排的视频（番名 → vid_dict），维护脚本用

    def __post_init__(self) -> None:
        self.stats["start"] = self.season.now
        self.stats["requests"] = 0
