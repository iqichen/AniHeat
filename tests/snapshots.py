"""Prediction data for isolated legacy fixtures only."""
import json
from anidb.db_v2.v2_schema import open_v2

_CURVE_FIELDS = (
    "p_total", "p_remain", "p_next_30", "p_next_90", "window_start",
    "window_end", "window_prob", "announced", "announce_date", "status",
)

def seed_curves(repo, as_of: str, model_version: str, rows: list[dict], *, replace_batch=False) -> int:
    """同批同番覆盖整行，返回处理的输入行数。as_of 应使用统一 ISO 格式。"""
    from anidb import CATALOG
    if repo.db_path.resolve() == CATALOG:
        raise PermissionError("预测只能由 AniEcho 发布")
    if not as_of or not model_version:
        raise ValueError("as_of 和 model_version 不能为空")
    columns = ("ip_id", *_CURVE_FIELDS)
    if replace_batch:
        if not rows:
            raise ValueError("拒绝发布空预测批次")
        columns += ("prediction_source", "generation_id")
    names = ", ".join(columns)
    placeholders = ", ".join("?" for _ in columns)
    updates = ", ".join(f"{name}=excluded.{name}" for name in columns)
    with open_v2(repo.db_path) as con:
        con.execute("BEGIN IMMEDIATE")
        missing = {row["bgm_id"] for row in rows if row.get("anime_id") is None}
        ids = {bid: (aid, ip) for bid, aid, ip in con.execute("""
            SELECT bgm_id, anime_id, ip_id FROM anime WHERE bgm_id IN (SELECT value FROM json_each(?))
        """, (json.dumps(list(missing)),))} if missing else {}
        if replace_batch:
            con.execute("INSERT OR REPLACE INTO echo_meta(key,value) VALUES ('curve_active_version',?)",
                        (model_version,))
            con.execute("DELETE FROM curve_snapshot WHERE as_of=? AND model_version=?", (as_of, model_version))

        def values(row):
            aid = row.get("anime_id")
            if aid is None:
                aid, ip = ids[row["bgm_id"]]
                row = dict(row, ip_id=row.get("ip_id", ip))
            if row.get("status") in ("completed", "announced") or row.get("announced"):
                row = dict(row, p_remain=None, p_next_30=None, p_next_90=None,
                           window_start=None, window_end=None, window_prob=None)
            return (as_of, model_version, aid, *(row.get(name) for name in columns))

        con.executemany(f"""
            INSERT INTO curve_snapshot (as_of, model_version, anime_id, {names})
            VALUES (?, ?, ?, {placeholders})
            ON CONFLICT(as_of, model_version, anime_id) DO UPDATE SET {updates}
        """, (
            values(row)
            for row in rows
        ))
    return len(rows)
