"""热度计分：单个视频热度、时间衰减、视频系数，以及番剧和角色的总分。"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from backend.lib import config
from backend.lib.common import extract_video_id, global_clean, split_char_family_name
from backend.rank import names_db
from backend.lib.config import HEAT_VIRAL_CAP_RATIO
from backend.rank.cast import Character, fixed_aliases

if TYPE_CHECKING:
    from backend.rank.run_state import RankRun
    from backend.rank.season import SeasonContext


def parse_duration_minutes(duration_str: str) -> float:
    parts = str(duration_str).split(":")
    try:
        if len(parts) == 3:
            return int(parts[0]) * 60 + int(parts[1]) + int(parts[2]) / 60.0
        if len(parts) == 2:
            return int(parts[0]) + int(parts[1]) / 60.0
        if len(parts) == 1:
            return int(parts[0]) / 60.0
    except Exception:
        pass
    return config.HEAT_DURATION_FALLBACK


def adjusted_video_heat(v: dict) -> float:
    cached = v.get("_heat")
    if cached is not None:
        return cached
    try:
        view = int(v.get("play", 0))
        raw_danmaku = int(v.get("video_review", 0))
        reply = int(v.get("review", 0))
        like = int(v.get("like", 0))
        favorites = int(v.get("favorites", 0))
        duration_str = v.get("duration", "1:0")
    except Exception:
        return 0.0
    if view < 1:
        return 0.0

    duration_min = max(config.HEAT_MIN_DURATION, parse_duration_minutes(duration_str))
    # 三项都换算成「等效播放」，再按 HEAT_SHARE 的目标占比加权（系数由全体视频的总量比反推）
    approval = max(like, 0) + config.HEAT_FAV_WEIGHT * max(favorites, 0)
    interaction = max(raw_danmaku, 0) / math.sqrt(duration_min) + config.HEAT_REPLY_WEIGHT * max(reply, 0)
    wv, wa, wi = config.HEAT_SHARE
    heat = (
        wv * view
        + wa * approval / config.HEAT_APPROVAL_PER_VIEW
        + wi * interaction / config.HEAT_INTERACT_PER_VIEW
    )
    if duration_min < config.HEAT_SHORT_MIN:
        heat *= math.exp(duration_min / config.HEAT_SHORT_MIN - 1.0)
    v["_heat"] = heat
    return heat


def get_pubdate_multiplier(pubdate: int, season: "SeasonContext") -> float:
    """当前季度按日均播放算，再按半衰期衰减；历史季度不衰减。"""
    if not pubdate:
        return 0.0
    if season.history:
        return config.HISTORY_HEAT_BASE
    age = max((season.now - pubdate) / 86400.0, 0.0)
    k = config.DECAY_DAY_OFFSET
    return config.DECAY_HEAT_BASE / (age + k) * (0.5 ** (age / config.DECAY_HALF_LIFE_DAYS))


def score_heats(
    heats: list[float],
    *,
    anime_name: str = "",
    char_name: str = "",
    bgm_id: int | None = None,
) -> tuple[float, float]:
    """汇总一组视频热度：单条爆款封顶到总量的 HEAT_VIRAL_CAP_RATIO，再取前 HEAT_SUM_MAX 条直接相加。
    返回 (总热度, 封顶后的最高单条)。角色再乘这部番在 name_rules 里给这个角色写的系数。"""
    ordered = sorted((h for h in heats if h and h > 0), reverse=True)
    if not ordered:
        return 0.0, 0.0

    for _ in range(config.HEAT_VIRAL_CAP_ROUNDS):
        chunk = ordered[: config.HEAT_SUM_MAX]
        total = sum(chunk)
        if total <= 0:
            break
        top = ordered[0]
        if top / total <= HEAT_VIRAL_CAP_RATIO + 1e-12:
            break
        ordered[0] = max((HEAT_VIRAL_CAP_RATIO / (1.0 - HEAT_VIRAL_CAP_RATIO)) * (total - top), 0.0)
        ordered.sort(reverse=True)

    score = sum(ordered[: config.HEAT_SUM_MAX])
    if char_name:
        score *= char_heat_scale(anime_name, char_name, bgm_id)
    return score, ordered[0]


def char_heat_scale(anime_name: str, char_name: str, bgm_id=None) -> float:
    """这部番、这个角色的系数。规则按这部番所属 IP 取（names_db.anime_rules），角色名按搜索名（分隔符前面的一截）比对。没写是 1。

    好几条规则都套得上时，用键更长的那条。"""
    want = global_clean(split_char_family_name(char_name))
    if not want or not str(anime_name or "").strip():
        return 1.0
    best_len = -1
    best = 1.0
    for key, rule in names_db.anime_rules(bgm_id):
        scales = rule.get("heat_scale") or {}
        if not scales:
            continue
        hit = None
        for name, scale in scales.items():
            if global_clean(split_char_family_name(str(name))) == want:
                hit = float(scale)
                break
        if hit is None:
            continue
        key_len = len(global_clean(key))
        if key_len > best_len:
            best_len = key_len
            best = hit
    return best


def main_char_match_rules(main_chars: set[str]) -> list[tuple[str, bool]]:
    """主角匹配规则：(清洗名, 是否 4 字以上)。4 字以上 tag 包含即可，短名要 tag 整词相等。"""
    return [(global_clean(name), len(name) >= config.MAIN_CHAR_SUBSTR_MIN_LEN) for name in main_chars]


def get_anime_video_coefficient(
    v: dict,
    main_char_rules: list[tuple[str, bool]],
    search_norm: str,
    alias_norms: list[str],
) -> float:
    tags_lower = v.get("parsed_tags_lower", [])
    tags_set = v.get("parsed_tags_set") or set(tags_lower)
    title_norm = v.get("title_clean") or ""
    tags_norm = v.get("parsed_tags_lower") or []

    tag_has_anime = False
    title_has_anime = False
    if search_norm:
        if any(search_norm in t for t in tags_norm):
            tag_has_anime = True
        if search_norm in title_norm:
            title_has_anime = True
    for alias_norm in alias_norms:
        if not alias_norm:
            continue
        if any(alias_norm in t for t in tags_norm):
            tag_has_anime = True
        if alias_norm in title_norm:
            title_has_anime = True

    char_tag_count = 0
    hit_long_name = False
    for clean_name, is_long in main_char_rules:
        if is_long:
            hit = any(clean_name in t for t in tags_lower)
        else:
            hit = clean_name in tags_set
        if hit:
            char_tag_count += 1
            if len(clean_name) >= config.ANIME_LONG_CHAR_MIN_LEN:
                hit_long_name = True

    if tag_has_anime:
        return config.ANIME_TAG_COEF
    if title_has_anime:
        if char_tag_count > 1:
            return config.ANIME_TAG_COEF
        return config.ANIME_TITLE_ONLY_COEF
    if char_tag_count > 1:
        return config.ANIME_MULTI_CHAR_COEF
    if char_tag_count == 1:
        return config.ANIME_SINGLE_CHAR_COEF if hit_long_name else config.ANIME_SINGLE_SHORT_CHAR_COEF
    return 0.0


def anime_split_factor(v: dict, anime_keys: list[list[str]]) -> float:
    """视频 tag 里出现几部本季番（anime_keys 是这一轮的本季番名键），热度就分成几份。"""
    cached = v.get("_split")
    if cached is not None:
        return cached
    tags = v.get("parsed_tags_lower") or []
    n = sum(1 for norms in anime_keys if any(k in t for k in norms for t in tags))
    factor = 1.0 / n if n > 1 else 1.0
    v["_split"] = factor
    return factor


def get_video_coefficient(v: dict, char: Character, *, decay: bool = True) -> float:
    return video_coef_source(v, char, decay=decay)[0]


def video_coef_source(v: dict, char: Character, *, decay: bool = True) -> tuple[float, str]:
    """返回 (系数, 来源)。来源是 "官名"，或命中的那个别名；系数 0 时来源为空。

    官名和手动别名是 ALIAS_WEIGHT_OFFICIAL。挖到的 tag 用 _alias_w 里的折扣。decay 为真时再乘同框衰减。往季不衰减。
    """
    official_lower = char.name_clean
    tags_lower = v.get("parsed_tags_lower", [])
    title_and_tags = f"{v.get('title_clean') or ''} {' '.join(tags_lower)}"

    frag_block = names_db.fragment_block(char.bgm_id)

    def hits(name: str) -> bool:
        """官名、别名同一条规则：tag 对上，或标题/tag 文本里出现，不论几个字。名字和番名重合的靠 heat_scale 打折。"""
        return bool(name) and (any(tag_hits_other_name(t, name, frag_block) for t in tags_lower) or name in title_and_tags)

    if hits(official_lower):
        base, source = config.ALIAS_WEIGHT_OFFICIAL, "官名"
    else:
        aw = getattr(char, "_alias_w", {})
        base, source = 0.0, ""
        for a in char.aliases:
            alias_l = global_clean(a)
            if alias_l == official_lower or not hits(alias_l):
                continue
            w = aw.get(a, config.ALIAS_WEIGHT_OFFICIAL)
            if w > base:
                base, source = w, a
        if base <= 0:
            return 0.0, ""

    if not decay:
        return base, source
    # 同框 n 个同番角色：先慢后快，w = 1 - 0.5*(n/N)^2，n ≥ N 时 0.5。往季不算。
    others = sum(
        1 for oc in char.anime_char_rules
        if oc != official_lower and any(tag_hits_other_name(t, oc, frag_block) for t in tags_lower)
    )
    return base * (1 - config.SIBLING_DECAY_MAX * min(others / config.SIBLING_FULL_N, 1.0) ** 2), source


def score_anime_vid_dict(run: "RankRun", full_name: str, vid_dict: dict) -> int:
    run.stats.setdefault("animes", set()).add(full_name)
    video_heats = []
    for video, coef in vid_dict.values():
        if coef <= 0:
            continue
        time_mult = get_pubdate_multiplier(video.get("pubdate", 0), run.season)
        if time_mult <= 0:
            continue
        video_heats.append(adjusted_video_heat(video) * coef * time_mult * anime_split_factor(video, run.anime_keys))
    score, _ = score_heats(video_heats, anime_name=full_name)
    run.stats.setdefault("anime_valid", {})[full_name] = len(video_heats)
    return int(score)


def score_character_now(run: "RankRun", char: Character) -> int:
    char_video_heats = []
    coef_cache: dict[str, float] = {}
    char.weighted_videos = list(getattr(char, "_pending_videos", {}).values())
    by_heat: dict[str, float] = {}
    by_count: dict[str, int] = {}
    for video, _ in char.weighted_videos:
        time_mult = get_pubdate_multiplier(video.get("pubdate", 0), run.season)
        if time_mult <= 0:
            continue
        vid = extract_video_id(video)
        if vid in coef_cache:
            continue
        coef, source = video_coef_source(video, char, decay=not run.season.history)
        coef_cache[vid] = coef
        contributed = adjusted_video_heat(video) * time_mult * coef
        if contributed > 0:
            label = char.official_name if source == "官名" else source
            by_heat[label] = by_heat.get(label, 0.0) + contributed
            by_count[label] = by_count.get(label, 0) + 1
            char_video_heats.append(contributed)
    key = (char.anime_name, char.official_name)
    run.stats.setdefault("chars", set()).add(key)
    if getattr(char, "_base_done", False):
        run.stats.setdefault("deep_chars", set()).add(key)
    fetch = getattr(char, "_fetch", {}) or {}
    names = [char.official_name] if char.official_name else []
    for alias in char.aliases[1:]:
        if alias not in names:
            names.append(alias)
    fixed_names = set(fixed_aliases(char))
    char._attr_heat = sum(by_heat.values())
    char._name_rows = []
    for name in names:
        if name == char.official_name:
            kind = "官名"
        elif name in fixed_names:
            kind = "手动"
        else:
            kind = "挖到"
        got = fetch.get(name) or {}
        char._name_rows.append({
            "name": name,
            "kind": kind,
            "pages": int(got.get("pages") or 0),
            "fetched": len(got.get("ids") or ()),
            "counted": by_count.get(name, 0),
            "heat": by_heat.get(name, 0.0),
        })
    char.score, _ = score_heats(
        char_video_heats,
        anime_name=char.anime_name,
        char_name=char.official_name,
        bgm_id=char.bgm_id,
    )
    char.valid_videos = len(char_video_heats)
    return int(char.score)


def tag_hits_other_name(tag: str, other: str, blocked: frozenset[str] = frozenset()) -> bool:
    """标签和名字对得上。

    整条相等，或标签是名字里的一段（至少两个字）才算。
    标签是名字里的一段（至少两个字）才算，这段若在 blocked（这部番所属 IP 的 fragment_block）里则除外。名字包在更长的标签里不算。
    """
    if not tag or not other:
        return False
    if tag == other:
        return True
    if len(tag) >= 2 and tag in other:
        # blocked = 这部番所属 IP 的 fragment_block（names_db.fragment_block）
        return tag not in blocked
    return False
