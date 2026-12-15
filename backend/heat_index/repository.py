"""单库 V2 与旧索引库共用返回结构。榜单使用各季当前版本，预测统一取最新一批。"""
from __future__ import annotations

from pathlib import Path

from backend.db_v2.kizashi_queries import load_latest_metrics
from backend.db_v2.v2_schema import open_v2
from backend.lib import db

from .schema import index_path, read_only, read_write, season_key

_TYPES = {
    "anime": None, "animes": None,
    "male": "M", "males": "M", "m": "M",
    "female": "F", "females": "F", "f": "F",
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


def _is_single(con):
    names = {r[0] for r in con.execute("""
        SELECT name FROM sqlite_master WHERE type='table'
        AND name IN ('ranking_run','ranking_entry','season_board')
    """)}
    return names == {"ranking_run", "ranking_entry"}


def _single_path(path):
    if not Path(path).is_file():
        return False
    with read_only(path) as con:
        return _is_single(con)


_V2_BOARDS = """
    SELECT b.run_id AS board_id, b.season, b.as_of AS captured_at, b.created_at AS indexed_at,
           count(CASE WHEN e.entity_type='anime' THEN 1 END) AS anime_count,
           count(CASE WHEN e.entity_type='char_m' THEN 1 END) AS male_count,
           count(CASE WHEN e.entity_type='char_f' THEN 1 END) AS female_count
    FROM ranking_run b LEFT JOIN ranking_entry e USING(run_id)
    WHERE b.is_current=1 AND b.period_type='seasonal' AND b.status<>'draft'
    GROUP BY b.run_id
"""
_V1_BOARDS = """
    SELECT board_id, season, captured_at, indexed_at, anime_count, male_count, female_count
    FROM season_board WHERE is_current=1
"""


def _boards(con):
    return _V2_BOARDS if _is_single(con) else _V1_BOARDS


def _ranks(kind, single):
    if not single:
        return "current_anime_rank" if kind == "anime" else "current_char_rank"
    if kind == "anime":
        details = "e.title AS title_raw"
        types = "e.entity_type='anime'"
    else:
        # 迁入榜的旧角色 ID 只存放在 entity_id，不能当作新 character 表的外键。
        details = """
            CASE e.entity_type WHEN 'char_m' THEN 'M' ELSE 'F' END AS gender,
            coalesce(e.char_id, CASE WHEN e.entity_id GLOB 'v1_char:*'
                       THEN CAST(substr(e.entity_id,9) AS INTEGER) END) AS char_id,
            e.title AS char_raw, coalesce(a.name_cn,a.name_jp,'') AS anime_raw
        """
        types = "e.entity_type IN ('char_m','char_f')"
    return f"""(
        SELECT b.run_id AS board_id, b.season, b.as_of AS captured_at,
               e.anime_id, a.bgm_id, coalesce(e.ip_id,a.ip_id) AS ip_id,
               e.rank, e.score, e.season_pct, {details},
               CASE WHEN b.source_board_id IS NOT NULL OR e.entity_id GLOB 'v1_*'
                    THEN coalesce(json_extract(e.flags_json,'$[0]'),'unresolved')
                    WHEN e.anime_id IS NULL THEN 'unresolved' ELSE 'exact' END AS match_status
        FROM ranking_run b JOIN ranking_entry e USING(run_id)
        LEFT JOIN anime a ON a.anime_id=e.anime_id
        WHERE b.period_type='seasonal' AND b.is_current=1 AND b.status<>'draft' AND {types}
    )"""


def _rows(con, sql, params=()):
    return [dict(row) for row in con.execute(sql, params)]


def _history(con, kind, condition, params):
    """先在所有当前榜上算同分中位秩，再筛选目标季度或实体。"""
    single = _is_single(con)
    view = _ranks(kind, single)
    join_key = "anime_id" if single else "bgm_id"
    identity = "r.anime_id," if single else ""
    if kind == "anime":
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
        SELECT r.season, r.captured_at, r.board_id, r.rank, {identity} r.bgm_id, r.ip_id,
            {details}, r.score, r.season_pct, r.match_status,
            CASE WHEN population=1 THEN 1.0
                 ELSE (below_count + (tie_count - 1) * 0.5) / (population - 1)
            END AS historyPct,
            {_CURVE_SELECT}
        FROM ranked r
        LEFT JOIN latest l ON 1=1
        LEFT JOIN curve_snapshot c ON c.as_of=l.as_of AND c.model_version=l.model_version
                                   AND c.{join_key}=r.{join_key}
        WHERE {condition}
        ORDER BY r.season, r.rank
    """, params)


class HeatIndexRepository:
    def __init__(self, index_db=None, anime_db=None, *, db_path=None):
        self.anime_db = anime_db or db.ANIME_DB
        self.index_db = index_path(index_db)
        if db_path is not None:
            self.index_db = Path(db_path)
            self.anime_db = db_path
        elif (index_db is None or anime_db is not None) and _single_path(self.anime_db):
            self.index_db = Path(self.anime_db)
        elif _single_path(self.index_db):
            self.anime_db = self.index_db

    def list_seasons(self) -> list[dict]:
        with read_only(self.index_db) as con:
            return _rows(con, _boards(con) + " ORDER BY season DESC")

    def get_board(self, season: str, board_type: str = "anime") -> dict | None:
        key = board_type.lower()
        if key not in _TYPES:
            raise ValueError(f"未知榜单类型 {board_type}")
        gender = _TYPES[key]
        with read_only(self.index_db) as con:
            board = con.execute(f"SELECT * FROM ({_boards(con)}) WHERE season=?",
                                (season_key(season),)).fetchone()
            if board is None:
                return None
            if gender:
                rows = _history(con, "char", "r.board_id=? AND r.gender=?", (board["board_id"], gender))
            else:
                rows = _history(con, "anime", "r.board_id=?", (board["board_id"],))
            return dict(board, board_type=board_type, rows=rows)

    def get_anime_history(self, bgm_id: int) -> list[dict]:
        with read_only(self.index_db) as con:
            return _history(con, "anime", "r.bgm_id=?", (bgm_id,))

    def get_ip_history(self, ip_id: str) -> list[dict]:
        """按季度、名次返回该 IP 下各番剧的榜单记录。"""
        with read_only(self.index_db) as con:
            return _history(con, "anime", "r.ip_id=?", (ip_id,))

    def get_char_history(self, char_id: int) -> list[dict]:
        with read_only(self.index_db) as con:
            return _history(con, "char", "r.char_id=?", (char_id,))

    def get_anime_characters_in_boards(self, bgm_id: int) -> list[dict]:
        """最好名次对应的整行及历史最高分。未识别的行各自保留。"""
        with read_only(self.index_db) as con:
            return _rows(con, f"""
                WITH records AS (
                    SELECT r.*, max(score) OVER entity AS best_score,
                        count(*) OVER entity AS appearances,
                        row_number() OVER (
                            entity ORDER BY rank, score DESC, season DESC, gender
                        ) AS position
                    FROM {_ranks("char", _is_single(con))} r WHERE bgm_id=?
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
            """, (bgm_id,))

    def get_anime_detail(self, bgm_id: int) -> dict | None:
        """单库详情，外部 ID 优先，未绑定 Bangumi 时允许按内部 ID 查找。"""
        with read_only(self.anime_db) as con:
            single = _is_single(con)
            row = con.execute("SELECT * FROM anime WHERE bgm_id=?", (bgm_id,)).fetchone()
            if not row and single:
                row = con.execute("SELECT * FROM anime WHERE anime_id=?", (bgm_id,)).fetchone()
            if not row:
                return None
            detail = dict(row)
            if single:
                detail.update(load_latest_metrics(con, row["anime_id"])[0])
            return detail

    def get_curve_snapshot(self, bgm_id: int) -> dict | None:
        with read_only(self.index_db) as con:
            source = ("SELECT c.*, a.bgm_id FROM curve_snapshot c JOIN anime a USING(anime_id)"
                      if _is_single(con) else "SELECT * FROM curve_snapshot")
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
        single = _single_path(self.index_db)
        key = "anime_id" if single else "bgm_id"
        with (open_v2(self.index_db) if single else read_write(self.index_db)) as con:
            def identity(row):
                if not single or row.get("anime_id") is not None:
                    return row[key]
                match = con.execute("SELECT anime_id FROM anime WHERE bgm_id=?", (row["bgm_id"],)).fetchone()
                if not match:
                    raise ValueError(f"找不到对应番剧 bgm_id={row['bgm_id']}")
                return match[0]

            con.executemany(f"""
                INSERT INTO curve_snapshot (as_of, model_version, {key}, {names})
                VALUES (?, ?, ?, {placeholders})
                ON CONFLICT(as_of, model_version, {key}) DO UPDATE SET {updates}
            """, (
                (as_of, model_version, identity(row), *(row.get(name) for name in columns))
                for row in rows
            ))
        return len(rows)

    def get_latest_curve_meta(self) -> tuple[str, str] | None:
        with read_only(self.index_db) as con:
            row = con.execute(_LATEST).fetchone()
            return tuple(row) if row else None

    def get_quadrants(self, season: str, heat_threshold: float = 0.75,
                      prob_threshold: float = 0.5) -> dict:
        """以季内百分位和剩余概率分组。无剩余概率时取总概率，缺预测单列。"""
        groups = {"high_high": [], "high_low": [], "low_high": [], "low_low": [], "unknown": []}
        board = self.get_board(season)
        if board:
            for row in board["rows"]:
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
        with read_only(self.index_db) as con:
            single = _is_single(con)
            key = "anime_id" if single else "bgm_id"
            source = ("SELECT c.*, a.bgm_id FROM curve_snapshot c JOIN anime a USING(anime_id)"
                      if single else "SELECT * FROM curve_snapshot")
            return _rows(con, f"""
                WITH latest AS ({_LATEST}),
                windows AS (
                    SELECT c.* FROM ({source}) c JOIN latest USING(as_of, model_version)
                    WHERE c.announced=0 AND c.window_prob IS NOT NULL
                    ORDER BY c.window_prob DESC, c.bgm_id LIMIT ?
                ), recent AS (
                    SELECT r.*, row_number() OVER (
                        PARTITION BY r.{key} ORDER BY r.season DESC, r.rank
                    ) AS pos FROM {_ranks("anime", single)} r
                )
                SELECT w.*, r.season, r.title_raw, r.rank, r.score, r.season_pct
                FROM windows w LEFT JOIN recent r ON r.{key}=w.{key} AND r.pos=1
                ORDER BY w.window_prob DESC, w.bgm_id
            """, (limit,))
