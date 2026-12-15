"""单库 V2 的 Kizashi 输入。按 anime_id 关联，保留没有外部 ID 的作品。"""
from __future__ import annotations

import json
import sqlite3

_ANIME_FIELDS = (
    "mal_score", "mal_members", "bgm_score", "bgm_votes", "bgm_wish", "bgm_doing",
    "bgm_collect", "bgm_on_hold", "bgm_dropped", "anilist_popularity", "anilist_favourites",
)


def _latest(field, *, ip=False, value=None):
    # 同一作品各平台独立更新。逐列取最新非空值，保留有效的 0。
    table, key = ("ip_metric_snapshot", "ip_id") if ip else ("anime_metric_snapshot", "anime_id")
    return f"""(SELECT m.{value or field} FROM {table} m
                WHERE m.{key}=a.{key} AND m.{field} IS NOT NULL
                ORDER BY m.captured_at DESC, m.source LIMIT 1)"""


_METRICS = ",\n".join([
    *(f"{_latest(field)} AS {field}" for field in _ANIME_FIELDS),
    *(f"{_latest(field, ip=True)} AS {field}" for field in ("bili_heat", "pixiv_illusts", "pixiv_query")),
    f"{_latest('bili_heat', ip=True, value='captured_at')} AS heat_updated_at",
])


def _rows(con, sql, args=()):
    cursor = con.cursor()
    cursor.row_factory = sqlite3.Row
    return [dict(row) for row in cursor.execute(sql, args)]


def load_latest_metrics(con, anime_id=None) -> list[dict]:
    """每部番一行，可按内部 ID 读取单部作品。"""
    where = "" if anime_id is None else "WHERE a.anime_id=?"
    return _rows(con, f"""
        SELECT a.anime_id, a.bgm_id, a.ip_id, {_METRICS}
        FROM anime a {where} ORDER BY a.anime_id
    """, () if anime_id is None else (anime_id,))


_FEATURES = f"""
    WITH credits AS (
        SELECT DISTINCT ap.anime_id, p.producer_id, trim(p.name) AS name,
               coalesce(p.category, 'other') AS category
        FROM anime_producer ap JOIN producer p USING(producer_id)
        WHERE trim(p.name) <> ''
        ORDER BY ap.anime_id, name, p.producer_id
    ), companies AS (
        SELECT anime_id, json_group_array(name) AS producers,
               json_group_array(category) AS prod_cats
        FROM credits GROUP BY anime_id
    )
    SELECT a.*, i.name_cn AS ip_name, i.name_jp AS ip_name_jp,
           coalesce(a.source_type_override, i.source_type, w.source_type) AS source_type,
           l.status, l.s2_announce_date, l.sequel_anime_id, l.announce_kind, l.exclusion_reason,
           w.source_id, w.title AS source_title,
           coalesce(ss.source_status, w.status) AS work_status,
           coalesce(ss.source_volumes, w.volumes) AS work_volumes,
           coalesce(ss.source_chapters, w.chapters) AS work_chapters,
           coalesce(ss.adapted_volume, s.adapted_volume) AS adapted_volume,
           coalesce(ss.adapted_chapter, s.adapted_chapter) AS adapted_chapter,
           ss.captured_at AS source_captured_at, c.producers, c.prod_cats,
           (SELECT count(*) FROM anime prev WHERE prev.ip_id=a.ip_id
            AND date(prev.start_date)<date(a.start_date)) AS ip_prev_count,
           {_METRICS}
    FROM anime a
    LEFT JOIN ip i USING(ip_id)
    LEFT JOIN sequel_label l ON l.anime_id=a.anime_id
    LEFT JOIN companies c ON c.anime_id=a.anime_id
    LEFT JOIN anime_source s ON s.anime_id=a.anime_id AND s.source_id=(
        SELECT src.source_id FROM anime_source src WHERE src.anime_id=a.anime_id
        ORDER BY src.is_primary DESC, src.source_id LIMIT 1)
    LEFT JOIN source_work w ON w.source_id=s.source_id
    LEFT JOIN source_snapshot ss ON ss.anime_id=a.anime_id AND ss.source_id=s.source_id
        AND ss.captured_at=(SELECT max(x.captured_at) FROM source_snapshot x
                            WHERE x.anime_id=a.anime_id AND x.source_id=s.source_id)
    WHERE 1=1
"""


def _features(con, condition):
    rows = _rows(con, _FEATURES + condition + " ORDER BY a.bgm_id, a.anime_id")
    for row in rows:
        for field in ("producers", "prod_cats"):
            row[field] = tuple(json.loads(row[field] or "[]"))
    return rows


def load_kizashi_training_rows(con) -> list[dict]:
    """返回有标签记录的候选样本，具体状态和时间截断由训练器决定。"""
    return _features(con, " AND l.anime_id IS NOT NULL")


def load_kizashi_inference_rows(con) -> list[dict]:
    """未标注作品也可推理，保留曲线计算所需的 MAL ID 和起止日期门槛。"""
    return _features(con, " AND a.mal_id IS NOT NULL AND a.start_date IS NOT NULL AND a.end_date IS NOT NULL")
