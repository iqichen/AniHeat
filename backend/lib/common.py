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

from backend.lib import manual_lists
from backend.lib.config import (
    ANIME_AFFIX_RE,
    COUNT_RATING_CURRENT_PERCENTILE,
    COUNT_RATING_MIN,
    COUNT_RATING_PERCENTILE,
    COUNT_RATING_SCORE_MIN,
    COUNT_RATING_SCORE_PERCENTILE,
    SEASON_ANCHORS,
    SEASON_OPTION_YEARS,
    TAG_HAN_MAX,
    TAG_LATIN_MAX,
)


def infer_current_season(now: datetime.datetime | None = None) -> tuple[int, int]:
    """按上海时间判断当前所在新番档，返回 (年, 1|4|7|10)。"""
    if now is None:
        now = timeutil.now()
    season_month = ((now.month - 1) // 3) * 3 + 1
    return now.year, season_month


def build_season_options(years: range | None = None) -> list[str]:
    """季度选项。当前年份不在列表里时补上。"""
    year_list = list(years if years is not None else SEASON_OPTION_YEARS)
    current_year, _ = infer_current_season()
    if current_year not in year_list:
        year_list.append(current_year)
        year_list.sort()
    options: list[str] = []
    for year in year_list:
        options.extend(f"{year}年{month}月" for month in SEASON_ANCHORS)
    return options


def past_season_options(now: datetime.datetime | None = None) -> list[str]:
    """当前档之前的季度。这些档用历史规则。"""
    year, month = infer_current_season(now)
    past: list[str] = []
    for option in build_season_options():
        match = re.fullmatch(r"(\d{4})年(\d+)月", option)
        if not match:
            continue
        option_year, option_month = int(match.group(1)), int(match.group(2))
        if (option_year, option_month) < (year, month):
            past.append(option)
    return past


@lru_cache(maxsize=1024)
def compile_spaced_name(name: str) -> re.Pattern[str]:
    """片名正则。词与词之间空格可有可无，大小写不敏感。"""
    tokens = [re.escape(token) for token in str(name).split() if token]
    if not tokens:
        return re.compile(r"(?!)")
    return re.compile(r"\s*".join(tokens), flags=re.IGNORECASE)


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


def tag_too_long(tag: str) -> bool:
    """挖到的 tag：汉字和假名合计超过上限，或英文字母超过上限，就丢掉。数字和标点不计数。"""
    han = latin = 0
    for ch in tag or "":
        o = ord(ch)
        if 0x4E00 <= o <= 0x9FFF or 0x3040 <= o <= 0x309F or 0x30A0 <= o <= 0x30FF:
            han += 1
        elif 65 <= o <= 90 or 97 <= o <= 122:
            latin += 1
    return han > TAG_HAN_MAX or latin > TAG_LATIN_MAX


@lru_cache(maxsize=16384)
def _global_clean_cached(text: str) -> str:
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"\s+", "", text)
    return _MATCH_PUNCT_RE.sub("", text)


def is_joint_name(name: str, anime_title: str, bgm_id=None) -> bool:
    """灰名单（搜「胜出词 角色名」）：搜索名清洗后 ≤2 字（C.C. → cc 也算），或这部番所属 IP 在
    tuning.json name_rules 的 joint 里写了。只比分隔符前面的一截。anime_title 不参与匹配，只为调用方便保留。
    """
    from backend.rank import names_db
    clean = global_clean(split_char_family_name(name))
    if len(clean or split_char_family_name(name)) <= 2:
        return True
    return any(
        clean in {global_clean(split_char_family_name(n)) for n in r.get("joint") or []}
        for _key, r in names_db.anime_rules(bgm_id)
    )


def global_clean(text: str) -> str:
    if not text:
        return ""
    return _global_clean_cached(str(text))


def invalid_alias(tag: str) -> bool:
    """屏蔽集（tuning.json alias_blocklist）：去掉空白后再对 patterns。模式本身编译时也去过空白。"""
    if not tag:
        return False
    raw = re.sub(r"\s+", "", str(tag))
    m = manual_lists.tuning()
    exact = m.alias_exact_lower
    clean = global_clean(raw).lower()
    if raw.strip("#＃").lower() in exact or clean in exact or clean in _exact_clean(m):
        return True
    return m.alias_patterns.search(raw) is not None


_exact_clean_cache: tuple[int, frozenset[str]] | None = None


def _exact_clean(m) -> frozenset[str]:
    """屏蔽集 exact 也按全局清洗后比（re：rise / re:rise、SSSS.DYNAZENON / ssssdynazenon 同一个词）。"""
    global _exact_clean_cache
    if _exact_clean_cache is None or _exact_clean_cache[0] != id(m):
        _exact_clean_cache = (id(m), frozenset(c for w in m.alias_exact if (c := global_clean(w).lower())))
    return _exact_clean_cache[1]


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


# 交给 B 站前先做 NFKC，所以全角冒号、问号会先变成半角。
# 套在词外面或黏在词尾：去掉，两边连起来。
_SEARCH_DROP = set("\"'“”‘’「」『』【】［］[]()（）〈〉《》<>!！#＃※")
# 感叹号单独处理：挨着英文字母或数字换成空格，两边都不是就去掉。
_SEARCH_BANG = set("!！")
# 隔开两个词：去掉后换成空格。间隔号都算隔开，不要和两边粘成一个词。
_SEARCH_SPACE = set("&＆×．.、，,?？@＠~～") | _MIDDLE_DOTS
# 装饰符号：两边都是汉字/假名时直接去掉连起来（少女☆歌剧 → 少女歌剧，B站用户不打符号），否则换成空格。
_SEARCH_DECOR = set("♥♡★☆♪")
# 名字里本来就有的，搜索时保留：/  :  -  ∞；数字中间的小数点也保留（2.43）。
# 英文缩写的点去掉连起来（C.C. → CC，A.I.C.O. → AICO）：B站把「C.C.」当「C」检索；其余的点按隔开处理（SSSS.古立特 → SSSS 古立特）。


def strip_search_marks(text: str) -> str:
    """交给 B 站的搜索词（bili.fetch_page 每次请求前都过一遍，所以库里名字带标点不影响实际搜索）。引号括号等直接去掉，英文缩写的点去掉（C.C. → CC），汉字之间的 ☆★♪♡ 去掉连起来，数字间的小数点保留，间隔号等换成空格，感叹号挨着英文字母或数字换空格、否则去掉，斜杠、冒号、连字符和 ∞ 保留。"""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", str(text))
    text = re.sub(r"(?<![A-Za-z])((?:[A-Za-z]\.){2,})", lambda m: m.group(1).replace(".", ""), text)
    kept: list[str] = []
    for i, ch in enumerate(text):
        if ch == "." and i > 0 and text[i - 1].isdigit() and text[i + 1:i + 2].isdigit():
            kept.append(ch)
            continue
        if ch in _SEARCH_DECOR:
            prev = kept[-1] if kept else ""
            nxt = text[i + 1:i + 2]
            if _is_cjk(prev) and _is_cjk(nxt):
                continue
            kept.append(" ")
            continue
        if ch.isspace() or ch in _SEARCH_SPACE:
            kept.append(" ")
            continue
        if ch in _SEARCH_BANG:
            # 感叹号：挨着英文字母或数字时换成空格（BASTARD！！暗黑破坏神 → BASTARD 暗黑破坏神），否则去掉（干物妹！小埋 → 干物妹小埋）
            prev = kept[-1] if kept else ""
            nxt = next((c for c in text[i + 1:] if c not in _SEARCH_BANG), "")
            if _is_ascii_alnum(prev) or _is_ascii_alnum(nxt):
                kept.append(" ")
            continue
        if ch in _SEARCH_DROP:
            continue
        if unicodedata.category(ch)[0] in ("P", "S") and ch not in "/:-∞":
            continue
        kept.append(ch)
    return re.sub(r" +", " ", "".join(kept)).strip()


def _is_cjk(ch: str) -> bool:
    return bool(ch) and ("\u3040" <= ch <= "\u30ff" or "\u3400" <= ch <= "\u9fff")


def _is_ascii_alnum(ch: str) -> bool:
    return bool(ch) and ch.isascii() and ch.isalnum()


def _drop_layout_spaces(text: str) -> str:
    """中文标题里的空格去掉。只要空格一侧是英文字母或数字（中英之间、英语单词之间）就留下，中间夹着的标点不算隔断。"""
    chars = list(text)

    def neighbor(idx: int, step: int) -> str:
        j = idx
        while 0 <= j < len(chars):
            ch = chars[j]
            if ch.isspace():
                return ""
            if unicodedata.category(ch)[0] in ("P", "S"):
                j += step
                continue
            return ch
        return ""

    out: list[str] = []
    i = 0
    while i < len(chars):
        if not chars[i].isspace():
            out.append(chars[i])
            i += 1
            continue
        j = i + 1
        while j < len(chars) and chars[j].isspace():
            j += 1
        left, right = neighbor(i - 1, -1), neighbor(j, 1)
        if left and right and (_is_ascii_alnum(left) or _is_ascii_alnum(right)):
            out.append(" ")
        i = j
    return "".join(out)


# 片名开头的「电影 / 剧场版 / 剧场总集篇…」：B站视频标题里多半不写，搜索词里去掉（用户定）。
_FILM_PREFIX_RE = re.compile(r"^\s*(?:电影|映画|劇場版|剧场版|新剧场版|剧场短篇|剧场总集篇|剧场版总集篇)\s*")


def strip_film_prefix(title: str) -> str:
    text = unicodedata.normalize("NFKC", str(title or "")).strip()
    return _FILM_PREFIX_RE.sub("", text) or text


def clean_anime_title(title: str) -> str:
    """B站搜索名：去掉开头的电影/剧场版、季数等，中文之间的排版空格去掉，中英之间留空格。"""
    if not title:
        return ""
    stripped = strip_anime_affixes(strip_film_prefix(title))
    compact = _drop_layout_spaces(stripped)
    compact = strip_search_marks(compact)
    if compact:
        return compact
    return global_clean(title)


# 一季的常用名表：{番名: [别名...]}。这是网页上这一轮的 ip.aliases（可删减），只作用于这一轮，不落盘。
# 搜索词永远是 IP 中文名加上这张表里的别名；表里没有这部番时用库里的 aliases。不含日文名。
CommonNames = dict[str, list[str]]


def clean_name_list(names) -> list[str]:
    """常用名统一成去空白、去重、保序的字符串列表。字符串按中英文逗号拆开。"""
    if isinstance(names, str):
        names = names.replace("，", ",").split(",")
    if not isinstance(names, (list, tuple)):
        return []
    out: list[str] = []
    for item in names:
        text = str(item).strip()
        if text and text not in out:
            out.append(text)
    return out


def attach_common_names(rows: list[dict] | None) -> CommonNames:
    """从目录行的 common_names（网页提交的这一轮别名）收出常用名表。空列表也保留，表示这一轮把别名删光了。"""
    table: CommonNames = {}
    for row in rows or []:
        if not isinstance(row, dict) or "common_names" not in row:
            continue
        title = row_title(row)
        if title and title not in table:
            table[title] = clean_name_list(row.get("common_names"))
    return table


def deduped_terms(terms: list[str]) -> list[str]:
    """按清洗后的文本去掉重复搜索词，保留先出现的那个。"""
    unique: list[str] = []
    seen: set[str] = set()
    for term in terms:
        key = global_clean(term)
        if term and key and key not in seen:
            seen.add(key)
            unique.append(term)
    return unique


def extract_video_id(v: dict) -> str:
    return str(v.get("bvid", v.get("aid", id(v))))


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
