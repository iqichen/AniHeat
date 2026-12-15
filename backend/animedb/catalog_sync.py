"""当季目录（直接读 anime.db）和 B站热度写回（heat_store）。
"""
from __future__ import annotations


# ===== catalog_sync：季度目录：只从 anime.db 的 anime 表读（按 anime.season 分季，月底开播的留在原季）。不联网、不读写季度缓存。
from backend.lib import db, manual_lists
from backend.lib.db import ANIME_DB as DB_PATH

MOVIE_TYPES = ("剧场版", "movie")

_SELECT = """select a.bgm_id, a.ip_id, a.name_cn, a.name_jp, a.type, a.start_date,
    (SELECT bgm_votes FROM anime_metric_snapshot m WHERE m.anime_id=a.anime_id
     AND bgm_votes IS NOT NULL ORDER BY captured_at DESC, source LIMIT 1) AS bgm_votes,
    (SELECT bgm_score FROM anime_metric_snapshot m WHERE m.anime_id=a.anime_id
     AND bgm_score IS NOT NULL ORDER BY captured_at DESC, source LIMIT 1) AS bgm_score
from anime a"""


def season_key(season: tuple[int, int]) -> str:
    """(2026, 4) → '2026-04'，和 anime.season 写法一致。"""
    return f"{season[0]}-{season[1]:02d}"


def _row(r) -> dict:
    start = (r["start_date"] or "")[:10]
    return {
        "title_cn": r["name_cn"] or r["name_jp"] or "",
        "title_jp": r["name_jp"] or "",
        "bangumi_id": int(r["bgm_id"]) if r["bgm_id"] is not None else None,
        "kind": "movie" if r["type"] in MOVIE_TYPES else "tv",
        "start_date": start or None,
        "bangumi_rating_total": int(r["bgm_votes"] or 0),
        "bangumi_rating": float(r["bgm_score"] or 0),
        "ban_status": manual_lists.ban_status(r["bgm_id"]) if r["bgm_id"] is not None else "none",   # none / soft 视频下架 / hard 搜索词屏蔽
    }


def _query(sql: str, args: tuple) -> list:
    return db.query(sql, args, DB_PATH)


def rows_for_season(season: tuple[int, int]) -> list[dict]:
    """这一季的目录行（anime.season 等于这一季的番；库里没有就空列表）。

    title_cn 用库里的中文名，start_date 用库里的开播日（YYYY-MM-DD，bili 按它定投稿时间窗，没有就不参与计算），
    评分人数/分数用库里的 bgm_votes / bgm_score（默认勾选和排序用）。
    common_names 不在这里填（只有网页提交的本轮常用名，见 server.jobs.apply_form）；没填时搜索用 IP 名。目录行不带角色：跑榜角色池只读库里的出场表（rank.names_db.lead_cast）。
    这一季库里的番都进目录。season 为空的（IP 主条目、清了季度不上榜的短篇/泡面番）不进任何季度，角色也不算。按 bgm_id 取用 rows_by_bgm。
    """
    sql = _SELECT + " where a.season = ? order by a.start_date, a.bgm_id"
    return [_row(r) for r in _query(sql, (season_key(season),))]


def rows_by_bgm(bgm_ids: list[int]) -> list[dict]:
    """按 bgm_id 取目录行，顺序同传进来的。库里没有的跳过。"""
    ids = [int(b) for b in bgm_ids if b]
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    found = {int(r["bgm_id"]): _row(r) for r in _query(_SELECT + f" where a.bgm_id in ({marks})", tuple(ids))}
    return [found[b] for b in dict.fromkeys(ids) if b in found]


def season_of_bgm(bgm_id: int | None) -> tuple[int, int] | None:
    """这部番的季度 (年, 档期月)：anime.season（YYYY-MM）。不在库里返回 None。"""
    if not bgm_id:
        return None
    rows = _query("select season from anime where bgm_id=?", (int(bgm_id),))
    if not rows or not rows[0][0]:
        return None
    y, m = str(rows[0][0]).split("-")[:2]
    return int(y), int(m)


def peer_rows(season: tuple[int, int]) -> list[dict]:
    """同季番：和热度榜同一份目录（rows_for_season）。"""
    return rows_for_season(season)


def peer_rows_by_bgm(bgm_id: int) -> list[dict]:
    """单部番的目录行（这部番没有季度时补进同季目录用）。"""
    return rows_by_bgm([int(bgm_id)])


# ===== heat_store：B站热度按 IP 存（ip_metric_snapshot），同一 IP 的各季共用一个值；
# 时间窗从这个 IP 最早一部开播到现在（不设 120 天上限）。库外的番不存。
import os

from backend.lib import timeutil


def ip_heat_target(bgm_id: int) -> dict | None:
    """这部番所属 IP 的热度口径：{ip_id, ip_name, first_start, rep_bgm_id, bgm_ids}。
    rep_bgm_id = 已开播的最新一季（用它的目录行/角色算番剧系数）；没有 IP 或还没有开播日返回 None。"""
    rows = _query("select ip_id from anime where bgm_id=?", (int(bgm_id),))
    if not rows or not rows[0][0]:
        return None
    ip_id = rows[0][0]
    today = timeutil.today_str()
    seasons = _query("select bgm_id, start_date from anime where ip_id=? and bgm_id is not null order by start_date", (ip_id,))
    aired = [(int(b), str(d)[:10]) for b, d in seasons if d and str(d)[:10] <= today]
    if not aired:
        return None
    name = _query("select name_cn from ip where ip_id=?", (ip_id,))
    return {"ip_id": ip_id, "ip_name": (name[0][0] if name else "") or "", "first_start": aired[0][1],
            "rep_bgm_id": aired[-1][0], "bgm_ids": [int(b) for b, _ in seasons]}


def ip_bgm_ids(ip_id: str) -> list[int]:
    return [int(r[0]) for r in _query("select bgm_id from anime where ip_id=? and bgm_id is not null", (ip_id,))]


def _every_season_banned(ip_id: str) -> bool:
    """每一季都在 banned 里。还有一季没进表，就该照常请求、写入实测。"""
    from backend.lib import manual_lists
    ids = ip_bgm_ids(ip_id)
    if not ids:
        return False
    banned = manual_lists.settled().bili_banned
    return all(b in banned for b in ids)


def adjusted_ip(ip_id: str, heat: int) -> int:
    """写库口径。这个 IP 每一季都封禁：记 0。否则写入实测。"""
    if _every_season_banned(ip_id):
        return 0
    return int(heat)


def ip_override(ip_id: str) -> int | None:
    """每一季都封禁时不请求，返回 0。还有正常季就返回 None，照常请求。"""
    if _every_season_banned(ip_id):
        return 0
    return None


def record_ip_heat(ip_id: str, heat: int) -> int:
    """写一个 IP，返回实际写进库的热度（套过 adjusted_ip）。库不在就不写。"""
    value = adjusted_ip(ip_id, heat)
    if not os.path.isfile(DB_PATH):
        return value
    from backend.heat import HeatStore

    quality = "rule_override" if value == 0 and _every_season_banned(ip_id) else "measured"
    HeatStore(anime_db=DB_PATH).append_ip_heat(ip_id, value, quality=quality, source="bili_legacy")
    return value
