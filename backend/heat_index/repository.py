"""查询只访问索引库。榜单使用各季当前版本，预测统一取最新一批。"""
from __future__ import annotations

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


def _rows(con, sql, params=()):
    return [dict(row) for row in con.execute(sql, params)]


def _history(con, kind, condition, params):
    """先在所有当前榜上算同分中位秩，再筛选目标季度或实体。"""
    if kind == "anime":
        view, partition, ties = "current_anime_rank", "", "score"
        details = "r.title_raw"
    else:
        view, partition, ties = "current_char_rank", "PARTITION BY gender", "gender, score"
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
        SELECT r.season, r.captured_at, r.board_id, r.rank, r.bgm_id, r.ip_id,
            {details}, r.score, r.season_pct, r.match_status,
            CASE WHEN population=1 THEN 1.0
                 ELSE (below_count + (tie_count - 1) * 0.5) / (population - 1)
            END AS historyPct,
            {_CURVE_SELECT}
        FROM ranked r
        LEFT JOIN latest l ON 1=1
        LEFT JOIN curve_snapshot c ON c.as_of=l.as_of AND c.model_version=l.model_version
                                   AND c.bgm_id=r.bgm_id
        WHERE {condition}
        ORDER BY r.season, r.rank
    """, params)


class HeatIndexRepository:
    def __init__(self, index_db=None, anime_db=None):
        self.index_db = index_path(index_db)
        self.anime_db = anime_db or db.ANIME_DB

    def list_seasons(self) -> list[dict]:
        with read_only(self.index_db) as con:
            return _rows(con, """
                SELECT board_id, season, captured_at, indexed_at, anime_count, male_count, female_count
                FROM season_board WHERE is_current=1 ORDER BY season DESC
            """)

    def get_board(self, season: str, board_type: str = "anime") -> dict | None:
        key = board_type.lower()
        if key not in _TYPES:
            raise ValueError(f"未知榜单类型 {board_type}")
        gender = _TYPES[key]
        with read_only(self.index_db) as con:
            board = con.execute("""
                SELECT board_id, season, captured_at, indexed_at, anime_count, male_count, female_count
                FROM season_board WHERE season=? AND is_current=1
            """, (season_key(season),)).fetchone()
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
            return _rows(con, """
                WITH records AS (
                    SELECT r.*, max(score) OVER entity AS best_score,
                        count(*) OVER entity AS appearances,
                        row_number() OVER (
                            entity ORDER BY rank, score DESC, season DESC, gender
                        ) AS position
                    FROM current_char_rank r WHERE bgm_id=?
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

    def upsert_curve_snapshots(self, as_of: str, model_version: str, rows: list[dict]) -> int:
        """同批同番覆盖整行，返回处理的输入行数。as_of 应使用统一 ISO 格式。"""
        if not as_of or not model_version:
            raise ValueError("as_of 和 model_version 不能为空")
        columns = ("ip_id", *_CURVE_FIELDS)
        names = ", ".join(columns)
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(f"{name}=excluded.{name}" for name in columns)
        with read_write(self.index_db) as con:
            con.executemany(f"""
                INSERT INTO curve_snapshot (as_of, model_version, bgm_id, {names})
                VALUES (?, ?, ?, {placeholders})
                ON CONFLICT(as_of, model_version, bgm_id) DO UPDATE SET {updates}
            """, (
                (as_of, model_version, row["bgm_id"], *(row.get(name) for name in columns))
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
            return _rows(con, f"""
                WITH latest AS ({_LATEST}),
                windows AS (
                    SELECT c.* FROM curve_snapshot c JOIN latest USING(as_of, model_version)
                    WHERE c.announced=0 AND c.window_prob IS NOT NULL
                    ORDER BY c.window_prob DESC, c.bgm_id LIMIT ?
                )
                SELECT w.*, r.season, r.title_raw, r.rank, r.score, r.season_pct
                FROM windows w LEFT JOIN current_anime_rank r
                  ON r.bgm_id=w.bgm_id AND (r.board_id, r.rank) = (
                      SELECT a.board_id, a.rank FROM current_anime_rank a
                      WHERE a.bgm_id=w.bgm_id ORDER BY a.season DESC, a.rank LIMIT 1
                  )
                ORDER BY w.window_prob DESC, w.bgm_id
            """, (limit,))
