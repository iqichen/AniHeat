"""作品与 Pixiv 读 AniDB。拆分库的 B 站热度只认 AniHeat 发布的快照。"""
from __future__ import annotations

from datetime import datetime, timezone
import re
import sqlite3

from anidb.db_v2.metrics import load_latest_metrics as legacy_metrics
from backend.db_v2.catalog import is_v3
from backend.lib import timeutil


_ANIME_FIELDS = (
    "mal_score", "mal_members", "bgm_score", "bgm_votes", "bgm_wish", "bgm_doing",
    "bgm_collect", "bgm_on_hold", "bgm_dropped", "anilist_popularity", "anilist_favourites",
)
_CACHE_QUALITIES = {"measured", "confirmed_empty", "rule_override"}
# 与 AniDB 相同的精度上限。fromisoformat 会直接截掉第七位小数，不能据此判定截止边界。
_STAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?"
    r"(Z|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])"
)


def _split(con):
    return any(row[1] == "heat" for row in con.execute("PRAGMA database_list"))


def heat_snapshots(con, *, known_at: datetime, ip_id=None, cache=False):
    """产出截止时刻（含）可用的时间与原始热度记录。实时缓存另有质量门槛。"""
    if known_at.utcoffset() is None:
        raise ValueError("热度截止时间须带时区")
    table = "heat.ip_heat" if _split(con) else "main.ip_metric_snapshot"
    strict = is_v3(con)
    cursor = con.cursor()
    cursor.row_factory = sqlite3.Row
    sql = f"SELECT ip_id,captured_at,source,bili_heat,quality,batch_id FROM {table}"
    if ip_id is not None:
        sql += " WHERE ip_id=?"
    for row in cursor.execute(sql, () if ip_id is None else (ip_id,)):
        if cache and row["quality"] not in _CACHE_QUALITIES:
            continue
        if not isinstance(row["bili_heat"], int) or row["bili_heat"] < 0:
            continue
        if any(not isinstance(row[k], str) or not row[k].strip() for k in ("source", "quality")):
            continue
        raw = row["captured_at"]
        if not isinstance(raw, str) or (strict and not _STAMP.fullmatch(raw)):
            continue
        try:
            stamp = datetime.fromisoformat(raw) if strict else timeutil.parse(raw)
            if stamp is not None and stamp <= known_at:
                yield stamp.astimezone(timezone.utc), row
        except (ValueError, OverflowError):
            continue


def latest_heat(con, ip_id, *, known_at: datetime, cache=False):
    if not ip_id:
        return None, None
    return max(heat_snapshots(con, known_at=known_at, ip_id=ip_id, cache=cache),
               key=lambda pair: (pair[0], pair[1]["source"], pair[1]["captured_at"]),
               default=(None, None))


def load_latest_metrics(con, anime_id=None, *, include_ip=True):
    """沿用详情字段。V2 保留原来的纯日期快照，V3 按同一截止时刻逐字段取值。"""
    if not is_v3(con):
        return legacy_metrics(con, anime_id)

    from anidb.catalog import metrics_at

    now = timeutil.now()
    split = _split(con)
    where = "" if anime_id is None else "WHERE anime_id=:aid"
    rows = con.execute(f"SELECT anime_id,bgm_id,ip_id FROM anime {where} ORDER BY anime_id",
                       {"aid": anime_id})
    result, by_ip = [], {}
    for aid, bid, ip in rows:
        anime = metrics_at(con, anime_id=aid, known_at=now)
        item = dict(anime_id=aid, bgm_id=bid, ip_id=ip)
        item.update({k: anime.get(k, {}).get("value") for k in _ANIME_FIELDS})
        if include_ip:
            if ip not in by_ip:
                metrics = metrics_at(con, ip_id=ip, known_at=now) if ip else {}
                heat = metrics.get("bili_heat", {})
                if split and ip:
                    _, row = latest_heat(con, ip, known_at=now)
                    heat = dict(value=row["bili_heat"], captured_at=row["captured_at"]) if row else {}
                by_ip[ip] = dict(
                    bili_heat=heat.get("value"), heat_updated_at=heat.get("captured_at"),
                    pixiv_illusts=metrics.get("pixiv_illusts", {}).get("value"),
                    pixiv_query=metrics.get("pixiv_query", {}).get("value"),
                )
            item.update(by_ip[ip])
        result.append(item)
    return result
