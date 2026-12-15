"""番剧排行：初筛、同 IP 合并、精排。所有状态都在传进来的 RankRun 里。"""
from __future__ import annotations

from backend.lib import config
from backend.rank import names_db
from backend.rank import restricted_anime
from backend.lib.common import (
    deduped_terms,
    extract_video_id,
    invalid_alias,
    match_key,
)
from backend.lib.config import (
    ANIME_ALIAS_CAND_MIN,
    ANIME_ALIAS_CAND_TOP,
    ANIME_SEARCH_PAGES,
)
from backend.lib.bili import (
    _anime_bounds,
    _packet_subject,
    bind_search_window,
    FAST_SEARCH_ORDER,
    load_page_or_park,
    paginate_keyword,
)
from backend.rank.cast import (
    apply_winning_search_term,
    start_of,
)
from backend.rank.scoring import (
    adjusted_video_heat,
    anime_split_factor,
    get_anime_video_coefficient,
    get_pubdate_multiplier,
    main_char_match_rules,
    score_anime_vid_dict,
)
from backend.rank.run_state import gather
from backend.rank.run_state import RankRun


def collapse_same_ip(
    scored: list[tuple[str, dict]],
    catalog: dict,
) -> list[tuple[str, dict]]:
    """同一 IP（库里 anime.ip_id，按 bgm_id 查）只保留分数最高的一部。scored 需已按分数从高到低排好。"""
    seen: set = set()
    kept: list[tuple[str, dict]] = []
    for name, info in scored:
        ip = names_db.anime_ip_key(catalog, name)
        if ip not in seen:
            seen.add(ip)
            kept.append((name, info))
    return kept


def screen_filter(catalog: dict, fast_ranked: list[tuple[str, float]]) -> tuple[list[tuple[str, float]], set[str]]:
    """初筛之后、精排之前：先同 IP 合并（只留初筛热度最高的一部），再判掉排不进前 N 的受限番剧（restricted_anime）。
    这样精排的 15 部都是能上榜的，掉了的由后面的候选补上。返回 (精排候选，按初筛热度排好；判掉的受限番剧)。"""
    board = [(n, i["score"]) for n, i in collapse_same_ip([(n, {"score": h}) for n, h in fast_ranked], catalog)]
    cut = restricted_anime.cut_after_screen(catalog, fast_ranked, board)
    return [(n, h) for n, h in board if n not in cut], cut


def _anime_search_setup(run: RankRun, full_name: str, data: dict) -> tuple[str, list[str], list[tuple[str, bool]], str, list[str]]:
    """番剧初筛和精排共用：绑定搜索窗口，返回 (主搜索词, 别名, 主角色匹配规则, 主词清洗键, 别名清洗键)。"""
    _packet_subject.set(("anime", full_name))
    if data.get("search_bounds"):   # 单番热度（name_heat）自带时间窗：2025 前开播的算到现在
        _anime_bounds.set(tuple(data["search_bounds"]))
    else:
        bind_search_window(start_of(full_name, data), run.season, data.get("bgm_id"))
    search_name = data.get("search_name", full_name)
    matched_aliases = list(data.get("aliases") or [])
    main_rules = main_char_match_rules(data.get("main_char_names", set()))
    return search_name, matched_aliases, main_rules, match_key(search_name), [match_key(a) for a in matched_aliases]


async def fast_eval_anime(run: RankRun, full_name: str, data: dict) -> tuple[str, dict]:
    search_name, matched_aliases, main_rules, search_norm, alias_norms = _anime_search_setup(run, full_name, data)
    terms = deduped_terms([search_name, *matched_aliases]) or [search_name or full_name]
    state = {"heat": -1.0, "term": terms[0], "vids": []}
    data["fast_all_vids"] = []
    data["term_pages"] = []

    def video_heat(v: dict) -> float:
        time_mult = get_pubdate_multiplier(v.get("pubdate", 0), run.season)
        if time_mult <= 0:
            return 0.0
        coef = get_anime_video_coefficient(v, main_rules, search_norm, alias_norms)
        if coef < config.ANIME_COEF_MIN:
            return 0.0
        return adjusted_video_heat(v) * coef * time_mult * anime_split_factor(v, run.anime_keys)

    def consider(term: str, videos: list[dict]) -> None:
        heat = sum(video_heat(v) for v in videos)
        if heat > state["heat"]:
            state["heat"] = heat
            state["term"] = term
            state["vids"] = videos
            data["fast_term"] = term

    first_page: list[dict] = []
    for term in terms:
        got = {"ok": False}

        def accept(page, term: str = term) -> None:
            got["ok"] = True
            consider(term, page.videos)
            data["fast_all_vids"].extend(page.videos)
            data["term_pages"].append({
                "name": term,
                "pages": 1 if page.videos else 0,
                "vids": list(page.videos),
            })
            if term == terms[0]:
                first_page.extend(page.videos)

        await load_page_or_park(run.fetcher, term, 1, accept, order=FAST_SEARCH_ORDER)
        if not got["ok"]:
            data["term_pages"].append({"name": term, "pages": 0, "vids": []})
    record_anime_alias_candidates(
        run, full_name, data, first_page, [search_norm, *alias_norms, match_key(full_name)], video_heat,
    )
    return full_name, state


def record_anime_alias_candidates(run: RankRun, full_name: str, data: dict, videos: list[dict], own_keys: list[str], heat_of) -> None:
    """番名首页里反复出现、但不含番名的长 tag。热度是这些首页视频自己的热度。"""
    if not videos:
        return
    own = [k for k in own_keys if k]
    other = [k for norms in run.anime_keys for k in norms if not any(k == o for o in own)]
    char_keys = {c.name_clean for c in data.get("chars", []) if getattr(c, "name_clean", "")}
    for c in data.get("chars", []):
        char_keys.update(getattr(c, "extra_cast_lower", ()))
    counts: dict[str, int] = {}
    for v in videos:
        for tag in set(v.get("parsed_tags_lower") or []):
            if len(tag) < 4:
                continue
            if any(k in tag or tag in k for k in own):
                continue
            if any(k in tag for k in other) or any(c in tag for c in char_keys if len(c) >= 2):
                continue
            if invalid_alias(tag):
                continue
            counts[tag] = counts.get(tag, 0) + 1
    picked = sorted((t for t, n in counts.items() if n >= ANIME_ALIAS_CAND_MIN), key=lambda t: -counts[t])
    raw = {match_key(t): t for v in videos for t in (v.get("parsed_tags") or [])}
    rows = []
    for tag in picked[:ANIME_ALIAS_CAND_TOP]:
        heat = sum(heat_of(v) for v in videos if tag in set(v.get("parsed_tags_lower") or []))
        rows.append((raw.get(tag, tag), counts[tag], len(videos), heat))
    run.anime_alias_cands[full_name] = rows


async def process_single_anime(run: RankRun, full_name: str, data: dict) -> tuple[str, dict]:
    search_name, _matched_aliases, main_rules, search_norm, alias_norms = _anime_search_setup(run, full_name, data)
    vid_dict: dict[str, tuple[dict, float]] = {}
    coef_cache: dict[str, float] = {}
    winner = data.get("fast_term") or search_name

    def coef_of(v: dict) -> float:
        vid = extract_video_id(v)
        cached = coef_cache.get(vid)
        if cached is None:
            cached = get_anime_video_coefficient(v, main_rules, search_norm, alias_norms)
            coef_cache[vid] = cached
        return cached

    deep_vids: list[dict] = []

    def consume(vids: list[dict]) -> None:
        for v in vids:
            vid = extract_video_id(v)
            if vid not in vid_dict:
                vid_dict[vid] = (v, coef_of(v))

    def consume_deep(vids: list[dict]) -> None:
        deep_vids.extend(vids)
        consume(vids)

    # 每个词的初筛第一页都留下。当前季度初筛按播放量、精排按综合，胜出词这两批不一样。
    consume(data.get("fast_all_vids") or [])

    def anime_heat(v: dict) -> float:
        c = coef_of(v)
        if c < config.ANIME_COEF_MIN:
            return 0.0
        return (adjusted_video_heat(v) * c * get_pubdate_multiplier(v.get("pubdate", 0), run.season)
                * anime_split_factor(v, run.anime_keys))

    def anime_total() -> float:
        return sum(anime_heat(v) for v, _ in vid_dict.values())

    pages = 0
    if winner and ANIME_SEARCH_PAGES > 0:
        pages = await paginate_keyword(run.fetcher, winner, ANIME_SEARCH_PAGES, consume_deep, heat_total=anime_total)
    data["eval_pages"] = pages
    data["name_rows"] = _anime_name_rows(data, winner, pages, deep_vids, vid_dict, anime_heat)
    return full_name, vid_dict


def _anime_name_rows(data: dict, winner: str, deep_pages: int, deep_vids: list[dict], vid_dict: dict, anime_heat) -> list[dict]:
    """每个搜索词一行：初筛页数加上胜出词的精排页数。热度归到标题或 tag 里对得上的那个词，对不上就归胜出词。"""
    pages: dict[str, int] = {}
    fetched: dict[str, set] = {}
    for rec in data.get("term_pages") or []:
        name = rec["name"]
        pages[name] = pages.get(name, 0) + int(rec["pages"])
        bucket = fetched.setdefault(name, set())
        for video in rec["vids"]:
            vid = extract_video_id(video)
            if vid:
                bucket.add(vid)
    if winner:
        pages[winner] = pages.get(winner, 0) + deep_pages
        bucket = fetched.setdefault(winner, set())
        for video in deep_vids:
            vid = extract_video_id(video)
            if vid:
                bucket.add(vid)
    heat: dict[str, float] = {}
    counted: dict[str, int] = {}
    for video, _coef in vid_dict.values():
        gained = anime_heat(video)
        if gained <= 0:
            continue
        blob = f"{video.get('title_clean') or ''} {' '.join(video.get('parsed_tags_lower') or [])}"
        hits = [name for name in pages if (key := match_key(name)) and key in blob]
        src = max(hits, key=lambda name: len(match_key(name))) if hits else winner
        if not src:
            continue
        heat[src] = heat.get(src, 0.0) + gained
        counted[src] = counted.get(src, 0) + 1
    return [
        {
            "name": name,
            "kind": "胜出词" if name == winner else "搜索词",
            "pages": pages[name],
            "fetched": len(fetched.get(name) or ()),
            "counted": counted.get(name, 0),
            "heat": heat.get(name, 0.0),
        }
        for name in pages
    ]


async def rank_animes(run: RankRun, anime_catalog: dict) -> list[tuple]:
    """勾上的番都做初筛，取前 DEEP_ANIME_COUNT 部精排。搜索词是这一轮初筛胜出的词。"""
    progress = run.progress
    total_fast = len(anime_catalog)
    fast_done = 0
    progress.begin("番剧初筛")

    async def traced_fast(full_name: str, data: dict) -> tuple[str, dict]:
        nonlocal fast_done
        try:
            result = await fast_eval_anime(run, full_name, data)
        finally:
            progress.advance(0.0, 0.32, total_fast)
        fast_done += 1
        if fast_done % 25 == 0 or fast_done == total_fast:
            shown = max(result[1]["heat"], 0.0)
            print(
                f"[初筛 {fast_done}/{total_fast}] {full_name} 热度={shown:,.0f} 词={data.get('fast_term', '')}",
                flush=True,
            )
        return result

    fast_states = await gather(
        traced_fast(name, data) for name, data in anime_catalog.items()
    )
    fast_ranked = sorted(
        ((name, max(state["heat"], 0.0)) for name, state in fast_states),
        key=lambda x: x[1],
        reverse=True,
    )
    apply_winning_search_term(anime_catalog)
    # 同 IP 合并、受限番剧前 N 在精排前就判掉，精排名额由后面的候选补满
    fast_ranked, run.restricted_cut = screen_filter(anime_catalog, fast_ranked)
    deep_anime_names = [name for name, _ in fast_ranked[:run.deep_count or config.DEEP_ANIME_COUNT]]
    return await _deep_and_rank(run, anime_catalog, deep_anime_names)


async def _deep_and_rank(run: RankRun, anime_catalog: dict, deep_anime_names: list[str]) -> list[tuple]:
    """精排 deep_anime_names，按分数排好、同 IP 合并，结果写进 run.board。"""
    run.deep_names = list(deep_anime_names)
    progress = run.progress
    deep_total = len(deep_anime_names)
    progress.begin("番剧精排")

    async def traced_deep(name: str):
        try:
            return await process_single_anime(run, name, anime_catalog[name])
        finally:
            progress.advance(0.32, 0.23, deep_total)

    if deep_total:
        prepared = await gather(traced_deep(name) for name in deep_anime_names)
    else:
        prepared = []
        progress.set(0.55, "番剧精排")
    results = []
    for full_name, vid_dict in prepared:
        run.anime_videos[full_name] = vid_dict
        score = score_anime_vid_dict(run, full_name, vid_dict)
        anime_catalog[full_name]["eval_heat"] = score
        results.append((full_name, score))
    scores = {name: {"score": score} for name, score in results}
    ranked = sorted(scores.items(), key=lambda x: x[1]["score"], reverse=True)
    ranked = collapse_same_ip(ranked, anime_catalog)
    run.board.catalog = anime_catalog
    run.board.animes = ranked
    return ranked
