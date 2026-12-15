"""单库 V2 榜单与预测查询。榜单使用各季当前版本，预测统一取最新一批。"""
from __future__ import annotations

import json
from pathlib import Path

from backend.db_v2.kizashi_queries import load_latest_metrics
from backend.db_v2.v2_schema import open_v2, season_key
from backend.heat.schema import read_only
from backend.lib import db

_TYPES = {
    "anime": "anime", "animes": "anime",
    "male": "male", "males": "male", "m": "male",
    "female": "female", "females": "female", "f": "female",
}
_CURVE_FIELDS = (
    "p_total", "p_remain", "p_next_30", "p_next_90", "window_start",
    "window_end", "window_prob", "announced", "announce_date", "status",
)
_CURVE_SELECT = ", ".join("c." + name for name in ("as_of", "model_version", *_CURVE_FIELDS))
_LATEST = """
    SELECT as_of, model_version FROM curve_snapshot
    ORDER BY as_of DESC, model_version DESC LIMIT 1
"""


_V2_BOARDS = """
    SELECT b.run_id AS board_id, b.season, b.as_of AS captured_at, b.created_at AS indexed_at,
           count(CASE WHEN e.entity_type='anime' THEN 1 END) AS anime_count,
           count(CASE WHEN e.entity_type='char_m' THEN 1 END) AS male_count,
           count(CASE WHEN e.entity_type='char_f' THEN 1 END) AS female_count
    FROM ranking_run b LEFT JOIN ranking_entry e USING(run_id)
    WHERE b.is_current=1 AND b.period_type=? AND b.status<>'draft'
    GROUP BY b.run_id
"""


def _decode(row):
    return {k.removesuffix("_json"): json.loads(v) if k.endswith("_json") else v
            for k, v in dict(row).items()}


def _ranks(kind):
    types = {"anime": "e.entity_type='anime'", "char": "e.entity_type IN ('char_m','char_f')",
             "all": "1"}[kind]
    return f"""(
        SELECT b.run_id AS board_id, b.season, b.as_of AS captured_at,
               e.anime_id, a.bgm_id, coalesce(e.ip_id,a.ip_id) AS ip_id,
               e.rank, e.score, e.season_pct, e.title AS title_raw,
               e.entity_type, e.entity_id, e.video_count, e.up_count, e.rank_delta,
               e.score_change_pct, e.flags_json,
               CASE e.entity_type WHEN 'char_m' THEN 'M' WHEN 'char_f' THEN 'F' END AS gender,
               coalesce(e.char_id, CASE WHEN e.entity_id GLOB 'v1_char:*'
                        THEN CAST(substr(e.entity_id,9) AS INTEGER) END) AS char_id,
               e.title AS char_raw, coalesce(a.name_cn,a.name_jp,'') AS anime_raw,
               CASE WHEN b.source_board_id IS NOT NULL OR e.entity_id GLOB 'v1_*'
                    THEN coalesce(json_extract(e.flags_json,'$[0]'),'unresolved')
                    WHEN e.anime_id IS NULL THEN 'unresolved' ELSE 'exact' END AS match_status
        FROM ranking_run b JOIN ranking_entry e USING(run_id)
        LEFT JOIN anime a ON a.anime_id=e.anime_id
        WHERE b.period_type=? AND b.is_current=1 AND b.status<>'draft' AND {types}
    )"""


def _rows(con, sql, params=()):
    return [dict(row) for row in con.execute(sql, params)]


def _history(con, kind, condition, params, period="seasonal"):
    """先在所有当前榜上算同分中位秩，再筛选目标季度或实体。"""
    params = (period, *params)
    view = _ranks(kind)
    if kind == "all":
        partition, ties = "PARTITION BY entity_type", "entity_type, score"
        details = """r.entity_type, r.entity_id, r.title_raw AS title, r.title_raw, r.gender,
                     r.char_id, r.char_raw, r.anime_raw, r.video_count, r.up_count,
                     r.rank_delta, r.score_change_pct, r.flags_json"""
    elif kind == "anime":
        partition, ties = "", "score"
        details = "r.title_raw"
    else:
        partition, ties = "PARTITION BY gender", "gender, score"
        details = "r.gender, r.char_id, r.char_raw, r.anime_raw"
    # SQL 片段仅来自本模块常量，所有查询值均用参数传入。
    return _rows(con, f"""
        WITH latest AS ({_LATEST}),
        ranked AS (
            SELECT r.*,
                rank() OVER ({partition} ORDER BY score) - 1 AS below_count,
                count(*) OVER (PARTITION BY {ties}) AS tie_count,
                count(*) OVER ({partition}) AS population
            FROM {view} r
        )
        SELECT r.season, r.captured_at, r.board_id, r.rank, r.anime_id, r.bgm_id, r.ip_id,
            {details}, r.score, r.season_pct, r.match_status,
            CASE WHEN population=1 THEN 1.0
                 ELSE (below_count + (tie_count - 1) * 0.5) / (population - 1)
            END AS historyPct,
            {_CURVE_SELECT}
        FROM ranked r
        LEFT JOIN latest l ON 1=1
        LEFT JOIN curve_snapshot c ON c.as_of=l.as_of AND c.model_version=l.model_version
                                   AND c.anime_id=r.anime_id
        WHERE {condition}
        ORDER BY r.season, r.rank
    """, params)


class HeatIndexRepository:
    def __init__(self, db_path=None):
        self.anime_db = Path(db_path or db.ANIME_DB)

    @property
    def index_db(self):
        """同一数据库路径的别名，不打开第二个连接。"""
        return self.anime_db

    @index_db.setter
    def index_db(self, path):
        self.anime_db = path

    def list_seasons(self, period: str = "seasonal") -> list[dict]:
        with read_only(self.anime_db) as con:
            return _rows(con, _V2_BOARDS + " ORDER BY season DESC", (period,))

    def list_weekly_runs(self, season: str | None = None, limit: int = 20) -> list[dict]:
        with read_only(self.anime_db) as con:
            return [_decode(r) for r in con.execute("""
                SELECT * FROM ranking_run WHERE period_type='weekly' AND status<>'draft' AND (? IS NULL OR season=?)
                ORDER BY as_of DESC,run_id DESC LIMIT ?
            """, (season, season_key(season) if season else None, max(0, limit)))]

    def get_boards(self, season: str, period: str = "seasonal") -> dict | None:
        """同一读快照中选定版本，历史百分位仅在同周期、同榜种内计算。"""
        if period not in ("seasonal", "weekly"):
            raise ValueError(period)
        key = season_key(season)
        with read_only(self.anime_db) as con:
            run = con.execute("""
                SELECT * FROM ranking_run WHERE season=? AND period_type=? AND is_current=1 AND status<>'draft'
            """, (key, period)).fetchone()
            if not run:
                return None
            rid = run["run_id"]
            groups = {"anime": [], "male": [], "female": []}
            evidence = {}
            for video in con.execute("SELECT * FROM ranking_top_video WHERE run_id=? ORDER BY position", (rid,)):
                evidence.setdefault((video["entity_type"], str(video["entity_id"])), []).append(dict(video))
            for row in _history(con, "all", "r.board_id=?", (rid,), period):
                entry = _decode(row)
                entry["run_id"] = rid
                entry["top_videos"] = evidence.get((entry["entity_type"], entry["entity_id"]), [])
                group = {"anime": "anime", "char_m": "male", "char_f": "female"}[entry["entity_type"]]
                if group == "anime":
                    for field in ("gender", "char_id", "char_raw", "anime_raw"):
                        entry.pop(field)
                else:
                    entry.pop("title_raw")
                groups[group].append(entry)
            return dict(_decode(run), board_id=rid, captured_at=run["as_of"], indexed_at=run["created_at"],
                        **groups, **{f"{k}_count": len(v) for k, v in groups.items()})

    def get_board(self, season: str, board_type: str = "anime", period: str = "seasonal") -> dict | None:
        key = board_type.lower()
        if key not in _TYPES:
            raise ValueError(f"未知榜单类型 {board_type}")
        board = self.get_boards(season, period)
        if not board:
            return None
        rows = board[_TYPES[key]]
        for group in ("anime", "male", "female"):
            del board[group]
        return dict(board, board_type=board_type, rows=rows)

    def get_anime_history(self, bgm_id: int, period: str = "seasonal") -> list[dict]:
        with read_only(self.anime_db) as con:
            return _history(con, "anime", "r.bgm_id=?", (bgm_id,), period)

    def get_ip_history(self, ip_id: str, period: str = "seasonal") -> list[dict]:
        """按季度、名次返回该 IP 下各番剧的榜单记录。"""
        with read_only(self.anime_db) as con:
            return _history(con, "anime", "r.ip_id=?", (ip_id,), period)

    def get_char_history(self, char_id: int, period: str = "seasonal") -> list[dict]:
        with read_only(self.anime_db) as con:
            return _history(con, "char", "r.char_id=?", (char_id,), period)

    def get_anime_characters_in_boards(self, bgm_id: int, period: str = "seasonal") -> list[dict]:
        """最好名次对应的整行及历史最高分。未识别的行各自保留。"""
        with read_only(self.anime_db) as con:
            return _rows(con, f"""
                WITH records AS (
                    SELECT r.*, max(score) OVER entity AS best_score,
                        count(*) OVER entity AS appearances,
                        row_number() OVER (
                            entity ORDER BY rank, score DESC, season DESC, gender
                        ) AS position
                    FROM {_ranks("char")} r WHERE bgm_id=?
                    WINDOW entity AS (
                        PARTITION BY char_id,
                          CASE WHEN char_id IS NULL THEN board_id END,
                          CASE WHEN char_id IS NULL THEN gender END,
                          CASE WHEN char_id IS NULL THEN rank END
                    )
                )
                SELECT char_id, bgm_id, ip_id, char_raw, anime_raw, gender, match_status,
                       rank AS best_rank, season AS best_season, score, season_pct,
                       best_score, appearances
                FROM records WHERE position=1 ORDER BY best_rank, best_score DESC, char_raw
            """, (period, bgm_id))

    def get_anime_detail(self, bgm_id: int) -> dict | None:
        """单库详情，外部 ID 优先，未绑定 Bangumi 时允许按内部 ID 查找。"""
        with read_only(self.anime_db) as con:
            row = con.execute("SELECT * FROM anime WHERE bgm_id=?", (bgm_id,)).fetchone()
            if not row:
                row = con.execute("SELECT * FROM anime WHERE anime_id=?", (bgm_id,)).fetchone()
            if not row:
                return None
            detail = dict(row)
            detail.update(load_latest_metrics(con, row["anime_id"])[0])
            return detail

    def get_curve_snapshot(self, bgm_id: int) -> dict | None:
        with read_only(self.anime_db) as con:
            source = "SELECT c.*, a.bgm_id FROM curve_snapshot c JOIN anime a USING(anime_id)"
            row = con.execute(f"""
                SELECT * FROM ({source}) WHERE (as_of,model_version)=({_LATEST}) AND bgm_id=?
            """, (bgm_id,)).fetchone()
            return dict(row) if row else None

    def upsert_curve_snapshots(self, as_of: str, model_version: str, rows: list[dict]) -> int:
        """同批同番覆盖整行，返回处理的输入行数。as_of 应使用统一 ISO 格式。"""
        if not as_of or not model_version:
            raise ValueError("as_of 和 model_version 不能为空")
        columns = ("ip_id", *_CURVE_FIELDS)
        names = ", ".join(columns)
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(f"{name}=excluded.{name}" for name in columns)
        with open_v2(self.anime_db) as con:
            def identity(row):
                if row.get("anime_id") is not None:
                    return row["anime_id"]
                match = con.execute("SELECT anime_id FROM anime WHERE bgm_id=?", (row["bgm_id"],)).fetchone()
                if not match:
                    raise ValueError(f"找不到对应番剧 bgm_id={row['bgm_id']}")
                return match[0]

            con.executemany(f"""
                INSERT INTO curve_snapshot (as_of, model_version, anime_id, {names})
                VALUES (?, ?, ?, {placeholders})
                ON CONFLICT(as_of, model_version, anime_id) DO UPDATE SET {updates}
            """, (
                (as_of, model_version, identity(row), *(row.get(name) for name in columns))
                for row in rows
            ))
        return len(rows)

    def get_latest_curve_meta(self) -> tuple[str, str] | None:
        with read_only(self.anime_db) as con:
            row = con.execute(_LATEST).fetchone()
            return tuple(row) if row else None

    def get_quadrants(self, season: str, heat_threshold: float = 0.75,
                      prob_threshold: float = 0.5, period: str = "seasonal") -> dict:
        board = self.get_board(season, period=period)
        return self.group_quadrants(board["rows"] if board else [], heat_threshold, prob_threshold)

    @staticmethod
    def group_quadrants(rows, heat_threshold: float = 0.75, prob_threshold: float = 0.5) -> dict:
        """以季内百分位和剩余概率分组。无剩余概率时取总概率，缺预测单列。"""
        groups = {"high_high": [], "high_low": [], "low_high": [], "low_low": [], "unknown": []}
        for row in rows:
            prob = row["p_remain"] if row["p_remain"] is not None else row["p_total"]
            if prob is None:
                groups["unknown"].append(row)
                continue
            heat = "high" if row["season_pct"] >= heat_threshold else "low"
            prediction = "high" if prob >= prob_threshold else "low"
            groups[f"{heat}_{prediction}"].append(row)
        return groups

    def get_golden_windows(self, limit: int = 30) -> list[dict]:
        """最新批次中未官宣且有窗口概率的番，附最近一次上榜信息。"""
        if limit <= 0:
            return []
        with read_only(self.anime_db) as con:
            source = "SELECT c.*, a.bgm_id FROM curve_snapshot c JOIN anime a USING(anime_id)"
            return _rows(con, f"""
                WITH latest AS ({_LATEST}),
                windows AS (
                    SELECT c.* FROM ({source}) c JOIN latest USING(as_of, model_version)
                    WHERE c.announced=0 AND c.window_prob IS NOT NULL
                    ORDER BY c.window_prob DESC, c.bgm_id LIMIT ?
                ), recent AS (
                    SELECT r.*, row_number() OVER (
                        PARTITION BY r.anime_id ORDER BY r.season DESC, r.rank
                    ) AS pos FROM {_ranks("anime")} r
                )
                SELECT w.*, r.season, r.title_raw, r.rank, r.score, r.season_pct
                FROM windows w LEFT JOIN recent r ON r.anime_id=w.anime_id AND r.pos=1
                ORDER BY w.window_prob DESC, w.bgm_id
            """, (limit, "seasonal"))
