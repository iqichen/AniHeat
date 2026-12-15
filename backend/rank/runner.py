"""主流程：从已勾选的番剧算出这一轮的番剧榜和角色榜。2016年1月起开放的季度都走这一套。"""
from __future__ import annotations


from backend.lib import common
from backend.lib import timeutil

from backend.lib.config import SEARCH_CONCURRENCY
from backend.lib import bili
from backend.lib.bili import BiliBiliFetcher
from backend.lib import node_pool
from backend.rank.cast import apply_round_char_picks, apply_winning_search_term, load_anime_catalog, season_anime_keys
from backend.rank.banned_slots import ensure_checked_blocked
from backend.rank import restricted_anime
from backend.rank.rank_anime import rank_animes
from backend.rank.rank_char import process_character_rankings
from backend.rank.heat_cache import save_deep_heat
from backend.rank.report import write_season_report
from backend.rank.run_state import RankRun


async def run_ranking(run: RankRun) -> None:
    """从已选番剧算出这一轮番剧榜和角色榜，结果留在 run.board。run.scope 为 anime 或 char 时只算一边。"""
    now = int(run.season.now)
    # 优先级：当前季度的榜 2，往季 3（详情页单查是 1）。这个协程里发的 B站请求都按它排队
    node_pool.bili_priority.set(node_pool.PRIO_OTHER if run.season.history else node_pool.PRIO_CURRENT)
    run.fetcher = BiliBiliFetcher(run, concurrency_limit=SEARCH_CONCURRENCY)
    bili.clear_window_cache()   # ip_order / 开播日在库里改了，下一轮就按新的算窗，不用重启

    # 番剧榜只算勾上的番。角色勾选与之无关：没勾番、但勾了角色的，也装进目录，只参加角色榜。
    cast_titles = set(run.included)
    if run.char_picks:
        picked_ids = {bid for (bid, _cid) in run.char_picks}
        for row in run.rows:
            bid = row.get("bangumi_id")
            title = common.row_title(row)
            if title and bid and int(bid) in picked_ids:
                cast_titles.add(title)
    anime_catalog, _keys = load_anime_catalog(run.rows, cast_titles, run.common_names)
    # 同季多部番分到同一条视频时，只在勾上的番之间均分
    run.anime_keys = season_anime_keys({n: d for n, d in anime_catalog.items() if n in run.included})
    apply_round_char_picks(anime_catalog, run.char_picks)
    board_catalog = {n: d for n, d in anime_catalog.items() if n in run.included}
    if run.scope != "char":
        await rank_animes(run, board_catalog)
        run.board.catalog = anime_catalog
        run.restricted_off_board = restricted_anime.off_board(run, anime_catalog)
        for name, info in run.board.animes:
            bid = (anime_catalog.get(name) or {}).get("bgm_id")
            if isinstance(info, dict) and bid:
                info["bgm_id"] = int(bid)
        ensure_checked_blocked(run)
    else:
        # 只跑角色：不请求番剧热度。搜索词用 IP 中文名和这一轮常用名。受限番剧前 N 用上次保存的番剧榜。
        run.board.catalog = anime_catalog
        run.deep_names = list(anime_catalog)
        run.restricted_off_board = restricted_anime.off_board_cached(run, anime_catalog)
        # 拼接搜索（灰名单、≤2 字名）用的胜出词：给了 fast_terms（上次整跑报告里的）就用它，没有的番用 IP 名
        for name, data in anime_catalog.items():
            if run.fast_terms and run.fast_terms.get(name):
                data["fast_term"] = run.fast_terms[name]
        apply_winning_search_term(anime_catalog)

    if run.scope != "anime":
        # 角色候选 = 勾上的番在库里的主角/配角（标了性别的，见 cast.load_anime_catalog）。
        # 网页上取消勾选的不精排，人还留在 all_cast 里参与同框和屏蔽。没走角色勾选（char_picks 为 None）则全部精排。
        # 热度榜测试 设 chars_from_deep：只精排进了番剧精排的那几部。
        candidate_chars = [c for d in anime_catalog.values() for c in d.get("chars", [])]
        if run.chars_from_deep:
            deep = set(run.deep_names)
            candidate_chars = [c for c in candidate_chars if c.anime_name in deep]
        # 受限番剧（run.restricted_off_board）的角色照样精排，出榜时只留进前 N 的（rank_char.board_rows）
        # 跨番屏蔽用所有番（含没深搜的、含这一轮取消勾选的）的全部角色
        run.board.all_cast = [c for d in anime_catalog.values() for c in d.get("chars", [])]
        if run.char_picks is not None:
            candidate_chars = [c for c in candidate_chars if getattr(c, "compute", True)]
        if run.only_char_ids is not None:
            candidate_chars = [c for c in candidate_chars if c.char_id in run.only_char_ids]

        await process_character_rankings(run, candidate_chars)
    run.progress.set(0.99, "正在出图")
    if run.save_board:
        save_deep_heat(run.season, run.board, now, getattr(run, "job_id", "") or "")
    if run.write_report:
        write_season_report(run, timeutil.now())

