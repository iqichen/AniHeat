"""受限番剧：判定和前 RESTRICTED_TOP_N 规则，全在这里。

受限番剧 = ip_order 为 NULL 的番（总集篇 / 剪辑版、衍生短篇、泡面番…），加上 settled.json「restricted_ips」（受限 IP）里 IP 的全部番。
判定只有一个入口 is_restricted_anime（集合在 names_db 读库时按 bgm_id 算好，缓存跟着 anime.db 和受限 IP 名单走）。

规则：
- 初筛热度在当季（和别的 IP 比）进前 RESTRICTED_TOP_N：上番剧榜，角色正常排；
- 没进，或没勾选：不精排、不上番剧榜；名下角色照样精排，但只有进角色榜（男女分开、合并删人前的全量排名）前 N 才留
  （rank_char.board_rows → limit_char_board）；
- 同一季同一角色有多次出场（同 IP 多部或跨 IP）只上榜一次：有不受限出场就用不受限的（哪怕热度更低），都受限或都不受限时取热度高的（pick_appearances）；
- 拿掉之后某个角色榜（男/女各算）不到 DASHBOARD_RANK_COUNT（15）人：拿掉的人按热度补回，直到 15 人，按热度排在正常位置。
"""
from __future__ import annotations

from backend.lib import config
from backend.rank import names_db
from backend.rank.run_state import RankRun

TOP_N = config.RESTRICTED_TOP_N


def is_restricted_anime(bid) -> bool:
    """这部番（bgm_id）是不是受限番剧。库外的番（没 bgm_id）不受限。"""
    return names_db.is_restricted_anime(bid)


def _pos(rank: list[tuple], ip, heat: float) -> int:
    """rank = [(ip, 热度), ...]：不同 IP 里比 heat 高的有几部 + 1。"""
    return 1 + sum(1 for other, h in rank if other != ip and h > heat)


def cut_after_screen(catalog: dict, fast_ranked: list[tuple[str, float]], board: list[tuple[str, float]]) -> set[str]:
    """初筛之后、精排之前（rank_anime.screen_filter 调）：fast_ranked 按初筛热度排好，board 是同 IP 合并后的。
    返回初筛排不进前 N 的受限番剧（不精排、不上番剧榜）。"""
    rank = [(names_db.anime_ip_key(catalog, n), h) for n, h in board]
    cut: set[str] = set()
    for name, heat in fast_ranked:
        if not is_restricted_anime((catalog.get(name) or {}).get("bgm_id")):
            continue
        pos = _pos(rank, names_db.anime_ip_key(catalog, name), heat)
        if pos > TOP_N:
            cut.add(name)
            print(f"[受限番剧] {name} 初筛热度第 {pos}，不上番剧榜，角色只留角色榜前 {TOP_N}", flush=True)
    return cut


def off_board(run: RankRun, catalog: dict) -> set[str]:
    """全量轮次：名下角色只留角色榜前 N 的番名 = 没勾选的受限番剧 + 初筛判掉的（run.restricted_cut）。
    顺带：判掉的里面搜索词屏蔽的，不占名次，接到番剧榜尾（banned_slots 认 force_tail）。"""
    from backend.rank.banned_slots import blocked_ids
    blocked = blocked_ids()
    for name in sorted(n for n in run.restricted_cut if n in catalog):
        bid = int(catalog[name].get("bgm_id") or 0)
        if bid in blocked:
            run.board.animes = list(run.board.animes) + [
                (name, {"score": catalog[name].get("eval_heat", 0.0), "bgm_id": bid, "force_tail": True})]
    return {n for n, d in catalog.items()
            if is_restricted_anime(d.get("bgm_id")) and (n not in run.included or n in run.restricted_cut)}


def off_board_cached(run: RankRun, catalog: dict) -> set[str]:
    """只跑角色的轮次（scope=char，不请求番剧热度）：番剧热度用这一季上次保存的番剧榜（cache/heat/deep_heat_*.json）。
    没勾选的、不在那份榜里的、排不进前 N 的受限番剧，名下角色都只留前 N。"""
    from backend.rank.heat_cache import latest_deep_heat
    record = latest_deep_heat(run.season) or {}
    cached = []   # (ip, 热度, bgm_id, 番名)
    for row in record.get("animes") or []:
        bid = row[2] if len(row) > 2 else None
        cached.append((names_db.ip_of(bid) or ("title", row[0]), float(row[1] or 0), bid, row[0]))
    if not cached:
        print(f"[受限番剧] 这一季没有保存的番剧榜，受限番剧的角色一律只留角色榜前 {TOP_N}", flush=True)
    rank = [(c[0], c[1]) for c in cached]
    out: set[str] = set()
    for name, data in catalog.items():
        bid = data.get("bgm_id")
        if not is_restricted_anime(bid):
            continue
        mine = [c for c in cached if (bid and c[2] == bid) or c[3] == name]
        if name not in run.included or not mine or _pos(rank, mine[0][0], mine[0][1]) > TOP_N:
            out.add(name)
    return out


def _char_key(c) -> tuple:
    return ("char", c.char_id) if c.char_id else (c.anime_name, c.official_name)


def pick_appearances(chars: list, off_board: set[str]) -> tuple[list[tuple], dict]:
    """角色榜去重（男或女，已过有效视频门槛）：同一 char_id 只留一次出场。
    优先不受限番剧的出场（哪怕热度更低）；同为受限或同为不受限时取热度高的。
    返回 (ranked, free)：ranked = [(角色键, Character)] 按热度从高到低；
    free = 角色键 → 不在 off_board 里的出场中热度最高的一次（给 limit_char_board 换用）。"""
    best: dict[tuple, object] = {}
    free: dict[tuple, object] = {}
    pref = lambda c: (not is_restricted_anime(c.bgm_id), c.score)
    for c in chars:
        key = _char_key(c)
        if key not in best or pref(c) > pref(best[key]):
            best[key] = c
        if c.anime_name not in off_board and (key not in free or c.score > free[key].score):
            free[key] = c
    ranked = sorted(best.items(), key=lambda kv: kv[1].score, reverse=True)
    return ranked, free


def limit_char_board(ranked: list[tuple], free: dict, off_board: set[str]) -> list:
    """角色榜（男或女）出榜：ranked = [(角色键, Character)] 按热度从高到低（合并、删人前的全量）；
    free = 角色键 → 这个角色在不受限番下的最高一次出场。
    挂在不在榜上的受限番剧（off_board）下、全量排名在前 N 以外的：有不受限出场就改用那一次，没有就拿掉；
    拿掉后不够 DASHBOARD_RANK_COUNT 人，拿掉的按热度补回到够数。返回留下的 Character（没排序）。"""
    kept, dropped = [], []
    for i, (key, c) in enumerate(ranked):
        if c.anime_name in off_board and i >= TOP_N:
            if key in free:
                c = free[key]
            else:
                dropped.append((i, c))
                continue
        kept.append(c)
    need = config.DASHBOARD_RANK_COUNT - len(kept)
    for i, c in dropped:
        if need > 0:
            kept.append(c); need -= 1
            print(f"[受限番剧] {c.official_name}（{c.anime_name}）全量第 {i + 1}，榜不满 {config.DASHBOARD_RANK_COUNT}，补回", flush=True)
        else:
            print(f"[受限番剧] {c.official_name}（{c.anime_name}）全量第 {i + 1}，不上榜", flush=True)
    return kept
