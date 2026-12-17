"""公共工具：季度与时间、文本清洗。不放任何"当前季度"或"这一轮"的全局状态。"""
from __future__ import annotations

import datetime
import os
import re
import unicodedata
from functools import lru_cache

import certifi
from backend.lib import timeutil

# requests 和 aiohttp 都用 certifi 的根证书。common 最先被导入，放这里各模块都生效。
os.environ.setdefault("SSL_CERT_FILE", certifi.where())
os.environ.setdefault("REQUESTS_CA_BUNDLE", certifi.where())

from backend.lib.config import (
    ANIME_AFFIX_RE,
    COUNT_RATING_CURRENT_PERCENTILE,
    COUNT_RATING_MIN,
    COUNT_RATING_PERCENTILE,
    COUNT_RATING_SCORE_MIN,
    COUNT_RATING_SCORE_PERCENTILE,
    SEASON_ANCHORS,
    RANK_OPEN_FROM_YEAR,
)


def infer_current_season(now: datetime.datetime | None = None) -> tuple[int, int]:
    """按上海时间判断当前所在新番档，返回 (年, 1|4|7|10)。"""
    if now is None:
        now = timeutil.now()
    season_month = ((now.month - 1) // 3) * 3 + 1
    return now.year, season_month


def build_season_options(years: range | None = None) -> list[str]:
    """季度选项。当前年份不在列表里时补上。"""
    current_year, _ = infer_current_season()
    year_list = list(years if years is not None else range(RANK_OPEN_FROM_YEAR, current_year + 1))
    if current_year not in year_list:
        year_list.append(current_year)
        year_list.sort()
    options: list[str] = []
    for year in year_list:
        options.extend(f"{year}年{month}月" for month in SEASON_ANCHORS)
    return options


def bangumi_rating_total(item: dict) -> int:
    try:
        return int(item.get("bangumi_rating_total") or 0)
    except (TypeError, ValueError):
        return 0


def bangumi_rating_score(item: dict) -> float:
    try:
        return float(item.get("bangumi_rating") or 0)
    except (TypeError, ValueError):
        return 0.0


def rating_percentile(total: int, totals: list[int]) -> float:
    """同季百分位，0–100。评分人数严格更少的番占比。只有一部时视为 100。"""
    n = len(totals)
    if n <= 1:
        return 100.0
    below = sum(1 for value in totals if value < total)
    return 100.0 * below / n


def default_anime_counted(item: dict, peers: list[dict], *, current: bool = False) -> bool:
    """默认勾选。电视动画和剧场版放在一起排。

    往季（current 为假）：评分人数达到 P60。7 分及以上放到 P40。
    一周新番（current 为真）：勾到 P30，不看分数。
    """
    totals = [bangumi_rating_total(peer) for peer in peers]
    percentile = rating_percentile(bangumi_rating_total(item), totals)
    if current:
        return percentile >= COUNT_RATING_CURRENT_PERCENTILE
    if bangumi_rating_score(item) >= COUNT_RATING_SCORE_MIN:
        return percentile >= COUNT_RATING_SCORE_PERCENTILE
    return percentile >= COUNT_RATING_PERCENTILE


def default_anime_checks(items: list[dict], *, current: bool = False) -> list[bool]:
    """和目录行一一对应的默认勾选。

    先按 default_anime_counted。有开播日的不足 COUNT_RATING_MIN 部时，按评分人数从高到低补到这个数。
    没有开播日的不补。已经多过的不减。
    """
    flags = [
        bool(item.get("start_date")) and default_anime_counted(item, items, current=current)
        for item in items
    ]
    short = COUNT_RATING_MIN - sum(flags)
    if short <= 0:
        return flags
    rest = [i for i, (item, on) in enumerate(zip(items, flags)) if item.get("start_date") and not on]
    rest.sort(key=lambda i: (-bangumi_rating_total(items[i]), row_title(items[i])))
    for i in rest[:short]:
        flags[i] = True
    return flags


# ==============================================================================
# 1. 文本清洗
# ==============================================================================
HTML_TAG_REGEX = re.compile(r"<[^>]+>")
# 比对时去掉冒号等符号。re:0 和 re0 是同一个键。季数不在这里处理。
_MATCH_PUNCT_RE = re.compile(r"[^\w\u4e00-\u9fff]")


@lru_cache(maxsize=16384)
def _global_clean_cached(text: str) -> str:
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"\s+", "", text)
    return _MATCH_PUNCT_RE.sub("", text)


def match_key(text: str) -> str:
    """比对键。先去掉季数、part、前后篇和剧场版，再做全局清洗。"""
    if not text:
        return ""
    return _match_key_cached(str(text))


def clean_html(text: str) -> str:
    return HTML_TAG_REGEX.sub("", text)


# 间隔号。中文库存 ·，日文库存 ・。半角 ･ 经 NFKC 会收成 ・；连字点 ‧、圆点 •、点乘 ⋅、词中点 ⸱ 不会变。
_MIDDLE_DOTS = frozenset("\u00b7\u30fb\uff65\u2027\u2022\u2219\u22c5\u2e31")
_CHAR_NAME_CUTS = ("·", "・", "/", "／", "（", "(", "＆", "&", "＝", "=", "：", ":")


def split_char_family_name(char_name: str) -> str:
    """官名的搜索词和榜单名。「姓·名」「阿库亚 / 星野爱久爱海」「春水（弟）」只留最先出现的分隔符前面的称呼。

    别名不进这里，库里写的整段拿去搜。左边只剩一个字母或一个字时不切，整段保留。半角句点不切，Dr.、Jr. 这类头衔要留住。
    """
    if not char_name:
        return ""
    cut = None
    for delimiter in _CHAR_NAME_CUTS:
        idx = char_name.find(delimiter)
        if idx != -1 and (cut is None or idx < cut):
            cut = idx
    if cut is None:
        return char_name.strip()
    head = char_name[:cut].strip()
    if len(head) <= 1:
        return char_name.strip()
    return head


def strip_anime_affixes(text: str) -> str:
    """去掉季数、part、前后篇和标题里的「剧场版」。括号及其中的内容保留。"""
    if not text:
        return ""
    folded = unicodedata.normalize("NFKC", str(text)).lower()
    folded = re.sub(r"\s+", " ", folded).strip()
    folded = ANIME_AFFIX_RE.sub(" ", folded)
    return re.sub(r"\s+", " ", folded).strip(" " + "".join(_MIDDLE_DOTS))


@lru_cache(maxsize=16384)
def _match_key_cached(text: str) -> str:
    stripped = strip_anime_affixes(text)
    if not stripped:
        return ""
    return _global_clean_cached(stripped)


def app_dir() -> str:
    """项目目录。"""
    from backend.lib.db import APP_DIR
    return APP_DIR


def cache_dir(sub: str = "") -> str:
    path = os.path.join(app_dir(), "cache", sub) if sub else os.path.join(app_dir(), "cache")
    os.makedirs(path, exist_ok=True)
    return path


def row_title(row: dict) -> str:
    """目录行的主键名：库里的中文名（anime.name_cn），没有就日文名。"""
    return str(row.get("title_cn") or row.get("title_jp") or "")
