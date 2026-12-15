"""角色排行：精排（库里当季出场角色全部精排，不初筛、不限名额）。手动别名全部搜。挖到的别名按 MINED_ALIASES。所有状态都在传进来的 RankRun 里。"""
from __future__ import annotations

from backend.lib import config
from backend.rank import names_db
from backend.rank import restricted_anime
from backend.lib.common import (
    clean_anime_title,
    extract_video_id,
    global_clean,
    invalid_alias,
    match_key,
    tag_too_long,
)
from backend.lib.config import (
    ALIAS_GENERIC_ANIME_MIN,
    ALIAS_WEIGHT_OFFICIAL,
    CHAR_SEARCH_PAGES,
    MINED_ALIASES,
    DEEP_TAG_MIN_COUNT,
    DEEP_TAG_MIN_SHARE,
)
from backend.lib.bili import (
    _packet_subject,
    bind_search_window,
    paginate_keyword,
)
from backend.rank.cast import (
    start_of,
    char_anime_keys,
    Character,
    fixed_aliases,
    is_char_graylisted,
    same_anime_chars,
)
from backend.rank.scoring import (
    adjusted_video_heat,
    get_pubdate_multiplier,
    get_video_coefficient,
    score_character_now,
    tag_hits_other_name,
    video_coef_source,
)
from backend.rank.run_state import gather
from backend.rank.run_state import FRAGMENT_REASON, RankRun


def pool_char_names(run: RankRun) -> list[tuple[int, str, str]]:
    """屏蔽池角色 (角色 id, IP, 清洗后的官名)，给片段规则用（不含别名）。"""
    bids = [int(r["bangumi_id"]) for r in run.rows or [] if isinstance(r, dict) and r.get("bangumi_id")]
    return [(cid, ip, key) for cid, ip, text in names_db.season_pool_char_names(bids) if (key := global_clean(text))]


def build_alias_ban_set(run: RankRun, all_chars: list[Character]) -> tuple[set[str], set[str]]:
    """这一季整词挡掉的 tag，以及其中的角色官名。自己的官名和库里别名在挖 tag 时排除。

    池子里有：这一季各番所属 IP 的全部角色官名和 character.aliases（不限这季出场；Fate、JOJO 按组共用）、
    没标性别的出场名、番名，以及同组 IP 的番剧官名和别名（各季中文名、IP 中文名、ip.aliases）。
    官名只挡、不写进报告；其余命中报告里记为「当季IP角色」。
    """
    banned: set[str] = set()
    official: set[str] = set()
    bids: list[int] = []
    for row in run.rows or []:
        if not isinstance(row, dict):
            continue
        bid = row.get("bangumi_id")
        if bid:
            bids.append(int(bid))
        title = row.get("title_cn") or row.get("title_jp") or ""
        if title and (key := match_key(title)):
            banned.add(key)
    for name, aliases in names_db.season_cast(bids).items():
        if key := global_clean(name):
            banned.add(key)
            official.add(key)
        for alias in aliases:
            if key := global_clean(alias):
                banned.add(key)
    for text in names_db.season_work_names(bids):
        if key := match_key(text):
            banned.add(key)
    # 名字按分隔符切开的每一段（含单字，特拉法尔加·罗 → 罗）：只挡挖别名，不影响搜索
    for text in names_db.season_mining_ban_names(bids):
        if key := global_clean(text):
            banned.add(key)
    for char in all_chars:
        for key in getattr(char, "extra_cast_lower", ()) or ():
            if key:
                banned.add(key)
                official.add(key)
        # 网页这一轮改过的别名也挡掉，免得别的角色挖走
        for alias in getattr(char, "round_aliases", None) or ():
            if key := global_clean(alias):
                banned.add(key)
        if char.anime_name and (key := match_key(char.anime_name)):
            banned.add(key)
    for data in (run.board.catalog or {}).values():
        for text in (data.get("search_name"), *(data.get("aliases") or [])):
            if text and (key := match_key(text)):
                banned.add(key)
    banned.discard("")
    official.discard("")
    return banned, official


def _bind_char(run: RankRun, char: Character) -> None:
    _packet_subject.set(("char", char.anime_name, char.official_name, char.gender))
    bind_search_window(start_of(char.anime_name, catalog=run.board.catalog), run.season,
                       (run.board.catalog.get(char.anime_name) or {}).get("bgm_id") or char.bgm_id)


def _char_page_tools(run: RankRun, char: Character, vid_dict: dict):
    """精排翻页用的系数缓存、入库和累计热度。
    视频系数按命中的是官名还是哪个别名取权重，不按搜索词再乘一遍。"""
    coef_cache: dict[str, float] = {}

    def coef_of(v: dict) -> float:
        vid = extract_video_id(v)
        cached = coef_cache.get(vid)
        if cached is None:
            cached = get_video_coefficient(v, char, decay=not run.season.history)
            coef_cache[vid] = cached
        return cached

    def consume_with_weight(alias_weight: float):
        def consume(vids: list[dict]) -> None:
            for v in vids:
                vid = extract_video_id(v)
                if vid not in vid_dict or vid_dict[vid][1] < alias_weight:
                    vid_dict[vid] = (v, alias_weight)
        return consume

    def char_heat(v: dict) -> float:
        return adjusted_video_heat(v) * get_pubdate_multiplier(v.get("pubdate", 0), run.season) * coef_of(v)

    def total_heat() -> float:
        return sum(char_heat(v) for v, _ in vid_dict.values())

    return coef_of, consume_with_weight, total_heat


def _remember_fetch(char: Character, name: str, vids: list[dict], pages: int) -> None:
    slot = getattr(char, "_fetch", None)
    if slot is None:
        slot = {}
        char._fetch = slot
    rec = slot.setdefault(name, {"pages": 0, "ids": set()})
    rec["pages"] += pages
    for video in vids:
        vid = extract_video_id(video)
        if vid:
            rec["ids"].add(vid)


async def fetch_char_base(run: RankRun, char: Character) -> bool:
    """精排第一段：官名翻页（灰名单用「番名 角色」）。"""
    _bind_char(run, char)
    fetcher = run.fetcher
    char._pending_videos = {}
    char._base_done = False
    char.aliases = [char.official_name]
    primary_kw = char.joint_keyword if is_char_graylisted(char) else char.official_name

    vid_dict: dict[str, tuple[dict, float]] = {}
    char._pending_videos = vid_dict
    char._fetch = {}
    _, consume_with_weight, total_heat = _char_page_tools(run, char, vid_dict)
    seen: list[dict] = []
    inner = consume_with_weight(ALIAS_WEIGHT_OFFICIAL)

    def consume(vids: list[dict]) -> None:
        seen.extend(vids)
        inner(vids)

    char.eval_pages = await paginate_keyword(
        fetcher, primary_kw, CHAR_SEARCH_PAGES, consume, heat_total=total_heat,
    )
    _remember_fetch(char, char.official_name, seen, char.eval_pages)
    char._base_done = True
    char.weighted_videos = list(vid_dict.values())
    return True


def fragment_pool(run: RankRun, char: Character, own: set[str]) -> list[str]:
    """片段规则比的名字：同 IP 和 ban_pool_groups 同组 IP 里别的角色的官名（清洗后，不含别名）。
    别的作品撞名（高木涉 / 高木同学）不算；自己的名字不算。"""
    ips = names_db.char_pool_ips(char.char_id)
    return [name for cid, ip, name in run.tag_pool_names
            if ip in ips and cid != char.char_id and name not in own]


def fragment_hit(key: str, pool: list[str]) -> str | None:
    """清洗后 ≥2 字的 tag 是池里某个名字的一段（前缀、后缀或中间）就返回那个名字。只向内包含：名字被 tag 包住不算。"""
    if len(key) < 2:
        return None
    return next((name for name in pool if key != name and key in name), None)


def char_tag_counts(run: RankRun, char: Character, vids: list[dict]) -> tuple[dict[str, int], int]:
    """精排视频里，tag 带官名的那些视频上其他 tag 的出现次数（每条视频算一次）。返回 (计数, 带官名视频数)。"""
    off = char.name_clean
    anime_keys = char_anime_keys(char)
    own = {off, *(global_clean(a) for a in fixed_aliases(char) if global_clean(a))}
    # 自己官名、别名切开的每一段也算自己的（特拉法尔加·罗 自己能挖到「罗」）
    own |= {key for text in (char.official_name, names_db.char_full_name(char.char_id), *fixed_aliases(char))
            for seg in names_db.name_segments(text) if (key := global_clean(seg))}
    frag_pool = fragment_pool(run, char, own)
    counts: dict[str, int] = {}
    blocked: dict[str, list] = {}
    carry = 0

    def block(tag: str, reason: str) -> None:
        blocked.setdefault(tag, [reason, 0])[1] += 1

    frag_block = names_db.fragment_block(char.bgm_id)
    for v in vids:
        tags = v.get("parsed_tags_lower") or []
        if not any(tag_hits_other_name(t, off, frag_block) for t in tags):
            continue
        carry += 1
        for tag in set(tags):
            if tag == off:
                continue
            if any(k in tag or tag in k for k in anime_keys):
                continue
            # 自己官名的一段（鲁迪 ⊂ 鲁迪乌斯）留给自己，不进屏蔽
            if len(tag) >= 2 and tag in off:
                pass
            elif (key := global_clean(tag)) in run.tag_global_banned and key not in own:
                if key not in run.tag_official_names:
                    block(tag, "当季IP角色")
                continue
            if invalid_alias(tag):
                block(tag, "屏蔽集")
                continue
            if (key := global_clean(tag)) not in own and (hit := fragment_hit(key, frag_pool)):
                block(tag, f"{FRAGMENT_REASON}：{hit}")
                continue
            if tag_too_long(tag):
                continue
            counts[tag] = counts.get(tag, 0) + 1
    char._blocked_counts = blocked
    return counts, carry


def _char_deep_vids(char: Character) -> list[dict]:
    pairs = getattr(char, "_pending_videos", None) or {}
    if pairs:
        return [v for v, _ in pairs.values()]
    return [v for v, _ in (getattr(char, "weighted_videos", None) or [])]


def pick_deep_tags(run: RankRun, chars: list[Character], *, refresh_generic: bool) -> None:
    """从官名视频里挖别名。够格的按出现次数从高到低留下，拿去搜的个数在 fetch_char_tag_pages。

    门槛：出现 ≥ DEEP_TAG_MIN_COUNT 次，且占带官名视频的 ≥ DEEP_TAG_MIN_SHARE。
    泛用词：在 ≥ ALIAS_GENERIC_ANIME_MIN 部番里都有 ≥3 条视频带它，不用。
    撞名：同番 ≥2 个角色都够格，谁都不给。
    """
    by_anime: dict[str, list[Character]] = {}
    for c in chars:
        by_anime.setdefault(c.anime_name, []).append(c)
    pools: dict[str, list[Character]] = {
        name: [c for c in same_anime_chars(run.board, group[0]) if _char_deep_vids(c)] or group
        for name, group in by_anime.items()
    }
    if refresh_generic:
        tag_animes: dict[str, int] = {}
        for name, group in pools.items():
            seen: dict[str, dict] = {}
            for c in group:
                for v in _char_deep_vids(c):
                    seen.setdefault(extract_video_id(v) or str(id(v)), v)
            per: dict[str, int] = {}
            for v in seen.values():
                for t in set(v.get("parsed_tags_lower") or []):
                    per[t] = per.get(t, 0) + 1
            for t, n in per.items():
                if n >= 3:
                    tag_animes[t] = tag_animes.get(t, 0) + 1
        run.generic_tags.clear()
        run.generic_tags.update(t for t, n in tag_animes.items() if n >= ALIAS_GENERIC_ANIME_MIN)

    for name, group in by_anime.items():
        pool = pools[name]
        qualified: dict[str, dict[str, int]] = {}
        stats: dict[str, dict[str, int]] = {}
        for c in pool:
            counts, carry = char_tag_counts(run, c, _char_deep_vids(c))
            c._deep_carry = carry
            stats[c.official_name] = counts
            qualified[c.official_name] = {
                t: n for t, n in counts.items()
                if t not in run.generic_tags and n >= DEEP_TAG_MIN_COUNT and n >= carry * DEEP_TAG_MIN_SHARE
            }
        owners: dict[str, list[str]] = {}
        for o, q in qualified.items():
            for t in q:
                owners.setdefault(t, []).append(o)
        for c in group:
            picked: list[tuple[str, int]] = []
            blocked: list[tuple[str, str, int]] = []
            for t, n in sorted(qualified.get(c.official_name, {}).items(), key=lambda x: (-x[1], x[0])):
                if len(owners.get(t, [])) >= 2:  # 同番几个角色都挖到，谁都不给；判错的写进 character.aliases
                    blocked.append((t, "同番撞名", n))
                    continue
                picked.append((t, n))
            c._deep_tags = picked
            carry = max(getattr(c, "_deep_carry", 0), 1)
            for t, n in stats.get(c.official_name, {}).items():
                if t in run.generic_tags and n >= DEEP_TAG_MIN_COUNT and n >= carry * DEEP_TAG_MIN_SHARE:
                    blocked.append((t, "泛用词（多部番都有）", n))
            for t, (reason, n) in (getattr(c, "_blocked_counts", None) or {}).items():
                if n >= DEEP_TAG_MIN_COUNT and n >= carry * DEEP_TAG_MIN_SHARE:
                    blocked.append((t, reason, n))
            if c in chars:
                run.blocked_tags[(c.anime_name, c.official_name)] = sorted(blocked, key=lambda x: (-x[2], x[0]))
                run.tag_carry[(c.anime_name, c.official_name)] = carry


async def fetch_char_tag_pages(run: RankRun, char: Character) -> None:
    """精排第二段：手动别名全部搜，翻页和权重都与官名相同，只是搜「胜出词 别名」。

    和手动别名相同的 tag 跳过，再按出现次数取 MINED_ALIASES 那么多个。
    """
    if not getattr(char, "_base_done", False):
        return
    _bind_char(run, char)
    fixed = fixed_aliases(char)
    raw = {match_key(t): t for v in _char_deep_vids(char) for t in (v.get("parsed_tags") or [])}
    taken = {match_key(a) for a in fixed}
    mined: list[tuple[str, int]] = []
    for tag, n in getattr(char, "_deep_tags", []) or []:
        text = raw.get(tag, tag)
        key = match_key(text)
        if not text or key in taken:
            continue
        taken.add(key)
        mined.append((text, n))
    mined = mined[:len(MINED_ALIASES)]
    tags = [text for text, _ in mined]
    char.aliases = [char.official_name, *fixed, *tags]
    char._alias_w = {a: ALIAS_WEIGHT_OFFICIAL for a in fixed}
    char._alias_w.update({text: weight for text, (_pages, weight) in zip(tags, MINED_ALIASES)})
    vid_dict = char._pending_videos
    _, consume_with_weight, total_heat = _char_page_tools(run, char, vid_dict)
    term = char.anime_term or clean_anime_title(char.anime_name)
    pages = 0

    async def search_alias(alias: str, n_pages: int, weight: float) -> None:
        nonlocal pages
        seen: list[dict] = []
        inner = consume_with_weight(weight)

        def consume(vids: list[dict]) -> None:
            seen.extend(vids)
            inner(vids)

        turned = await paginate_keyword(
            run.fetcher, f"{term} {alias}".strip(), n_pages, consume, heat_total=total_heat,
        )
        pages += turned
        _remember_fetch(char, alias, seen, turned)

    for alias in fixed:
        await search_alias(alias, CHAR_SEARCH_PAGES, ALIAS_WEIGHT_OFFICIAL)
    for alias, (n_pages, weight) in zip(tags, MINED_ALIASES):
        await search_alias(alias, n_pages, weight)
    char.eval_pages = getattr(char, "eval_pages", 0) + pages
    char.weighted_videos = list(vid_dict.values())


def absorb_anime_videos(run: RankRun, chars: list[Character]) -> None:
    """番剧精排已经拉到的视频，对得上这个角色的，补进角色视频。不再请求。

    角色自己搜到的同一条留着。补在别名搜索之后，不再为此发请求。
    只跑角色、没有番剧精排视频时无视频可补。
    """
    for char in chars:
        pool = getattr(char, "_pending_videos", None)
        anime_vids = run.anime_videos.get(char.anime_name) or {}
        if pool is None or not anime_vids:
            continue
        for vid, (video, _coef) in anime_vids.items():
            if not vid or vid in pool:
                continue
            if video_coef_source(video, char, decay=False)[0] <= 0:
                continue
            pool[vid] = (video, ALIAS_WEIGHT_OFFICIAL)


def _char_key(char: Character) -> tuple[str, str]:
    return (char.anime_name, char.official_name)


async def process_character_rankings(
    run: RankRun,
    all_chars: list[Character],
) -> None:
    progress = run.progress
    seen_chars: set[tuple[str, str]] = set()
    deduped = []
    for c in all_chars:
        key = _char_key(c)
        if key not in seen_chars:
            seen_chars.add(key)
            deduped.append(c)
    all_chars = deduped
    # 同番角色表从一开始就是这一轮的（列别名候选、同框衰减时要看同番其他角色）
    run.board.chars = {_char_key(c): c for c in all_chars}
    global_banned, official_names = build_alias_ban_set(run, [*all_chars, *run.board.all_cast])
    run.tag_global_banned.clear()
    run.tag_global_banned.update(global_banned)
    run.tag_official_names.clear()
    run.tag_official_names.update(official_names)
    run.tag_pool_names = pool_char_names(run)

    # 库里当季有出场、标了性别的角色全部精排，不限名额
    char_pool = all_chars

    progress.begin("角色精排")

    async def traced_char_base(char: Character):
        try:
            return await fetch_char_base(run, char)
        finally:
            progress.advance(0.55, 0.31, len(char_pool))

    if char_pool:
        await gather(traced_char_base(c) for c in char_pool)
    else:
        progress.set(0.86, "角色精排")
    pick_deep_tags(run, [c for c in char_pool if getattr(c, "_base_done", False)], refresh_generic=True)
    progress.begin("角色补全")

    async def traced_char_tags(char: Character):
        try:
            return await fetch_char_tag_pages(run, char)
        finally:
            progress.advance(0.86, 0.12, len(char_pool))

    if char_pool:
        await gather(traced_char_tags(c) for c in char_pool)
    else:
        progress.set(0.98, "角色补全")
    absorb_anime_videos(run, char_pool)
    for char in char_pool:
        score_character_now(run, char)

    # 同一季角色有两次及以上出场（同 IP 多部或跨 IP，如 卫宫家今天的饭 与 HF）：每部下各算一次（各自的窗和胜出词），只上榜一次，
    # 选哪一次见 restricted_anime.pick_appearances（不受限出场优先，同类里取热度高的）；作品名显示这一部的番名（不显示 IP 名）
    # 受限番剧的角色只留前 N、不够 15 时补回：见 restricted_anime.limit_char_board
    run.board.males = board_rows(char_pool, "男", run.restricted_off_board)
    run.board.females = board_rows(char_pool, "女", run.restricted_off_board)


def board_rows(chars: list, gender: str, off_board: set[str]) -> list[tuple]:
    """角色榜一栏（男或女）：有效视频够数的、按角色去重（pick_appearances）、受限番剧只留前 N 并补位（limit_char_board），按热度排。
    chars 只要有 gender / valid_videos / score / anime_name / official_name / bgm_id / char_id（maint/recompute_chars.py 用存下的榜拼）。"""
    pool = [c for c in chars
            if c.gender == gender and getattr(c, "valid_videos", 0) >= config.CHAR_MIN_VIDEOS]   # 有效视频不到 5 条：不上榜
    ranked, free = restricted_anime.pick_appearances(pool, off_board)
    kept = restricted_anime.limit_char_board(ranked, free, off_board)
    rows = [(c.official_name, {"score": int(c.score), "anime": c.anime_name, "key_anime": c.anime_name}) for c in kept]
    return sorted(rows, key=lambda x: x[1]["score"], reverse=True)

