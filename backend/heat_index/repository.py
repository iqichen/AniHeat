"""单库 V2 榜单与预测查询。榜单使用各季当前版本，预测统一取最新一批。"""
from __future__ import annotations

import json
from bisect import bisect_left, bisect_right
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
    WHERE as_of=(SELECT max(as_of) FROM curve_snapshot)
    ORDER BY (model_version=(SELECT value FROM schema_meta WHERE key='curve_active_version')) DESC,
             model_version DESC LIMIT 1
"""


_RUNS = """
    SELECT run_id,season,period_type,period_key,as_of,half_days,algorithm_version,
           baseline_json,stats_json,is_current,status,created_at
    FROM ranking_run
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
               e.char_id,
               e.title AS char_raw, coalesce(a.name_cn,a.name_jp,'') AS anime_raw,
               CASE WHEN e.anime_id IS NULL THEN 'unresolved' ELSE 'exact' END AS match_status
        FROM ranking_run b JOIN ranking_entry e USING(run_id)
        LEFT JOIN anime a ON a.anime_id=e.anime_id
        WHERE b.period_type=? AND b.is_current=1 AND b.status<>'draft' AND {types}
    )"""


def _rows(con, sql, params=()):
    return [dict(row) for row in con.execute(sql, params)]


def _provenance(con):
    # Read-only callers may open an older V2 file before web startup migrates it.
    fields = {r[1] for r in con.execute("PRAGMA table_info(curve_snapshot)")}
    return ", ".join("c." + k if k in fields else "NULL AS " + k
                     for k in ("prediction_source", "generation_id"))


_STAGE_KINDS = {"anime": "anime", "char_m": "male", "char_f": "female"}
# Each branch can stop at its own LIMIT on ix_entry_rank before any joins.
_STAGE_PICK = " UNION ALL ".join(
    f"""SELECT * FROM (SELECT * FROM ranking_entry
        WHERE run_id=:rid AND entity_type='{kind}' ORDER BY rank LIMIT :limit)"""
    for kind in _STAGE_KINDS
)


def _history(con, kind, condition, params, period="seasonal"):
    """先在所有当前榜上算同分中位秩，再筛选目标季度或实体。"""
    params = (period, *params)
    view = _ranks(kind)
    provenance = _provenance(con)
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
            {_CURVE_SELECT}, {provenance}
        FROM ranked r
        LEFT JOIN latest l ON 1=1
        LEFT JOIN curve_snapshot c ON c.as_of=l.as_of AND c.model_version=l.model_version
                                   AND c.anime_id=r.anime_id
        WHERE {condition}
        ORDER BY r.season, r.rank
    """, params)


class HeatIndexRepository:
    def __init__(self, db_path=None):
        self.db_path = Path(db_path or db.ANIME_DB)
        self._score_cache = (None, None)

    def _stage_scores(self, con, runs, period):
        # Published runs are immutable. Replacing any season invalidates all three distributions.
        key = (self.db_path, period, tuple(r["run_id"] for r in runs))
        previous, scores = self._score_cache
        if previous != key:
            scores = {kind: [] for kind in _STAGE_KINDS}
            for kind, value in con.execute("""
                SELECT e.entity_type, e.score FROM ranking_run b JOIN ranking_entry e USING(run_id)
                WHERE b.period_type=? AND b.is_current=1 AND b.status<>'draft'
            """, (period,)):
                scores[kind].append(value)
            for values in scores.values():
                values.sort()
            self._score_cache = (key, scores)
        return scores

    def get_stage(self, season: str | None = None, period: str = "seasonal", *, limit: int = 15) -> dict | None:
        """One read transaction for the active quarters, bounded rows, forecasts and evidence."""
        if period not in ("seasonal", "weekly"):
            raise ValueError(period)
        if not 1 <= limit <= 15:
            raise ValueError("舞台每榜仅支持 1 至 15 条")
        with read_only(self.db_path) as con:
            runs = con.execute("""
                SELECT b.run_id, b.season, b.as_of, b.period_type FROM ranking_run b
                WHERE b.is_current=1 AND b.status<>'draft'
                  AND EXISTS (SELECT 1 FROM ranking_entry e WHERE e.run_id=b.run_id)
                ORDER BY b.season DESC
            """).fetchall()
            seasonal = [r for r in runs if r["period_type"] == "seasonal"]
            weekly = [r for r in runs if r["period_type"] == "weekly"]
            if period == "weekly" and weekly:
                run = max(weekly, key=lambda r: (r["as_of"], r["run_id"]))
            else:
                if not seasonal:
                    return None
                key = season_key(season) if season and period == "seasonal" else seasonal[0]["season"]
                run = next((r for r in seasonal if r["season"] == key), None)
                if run is None:
                    return None
            period = run["period_type"]
            rid = run["run_id"]
            counts = dict.fromkeys(_STAGE_KINDS.values(), 0)
            for entity, size in con.execute("""
                SELECT entity_type, count(*) FROM ranking_entry WHERE run_id=? GROUP BY entity_type
            """, (rid,)):
                counts[_STAGE_KINDS[entity]] = size

            batch = con.execute(_LATEST).fetchone()
            day, version = batch or (None, None)
            scores = self._stage_scores(con, weekly if period == "weekly" else seasonal, period)
            groups = {name: [] for name in counts}
            selected = {}
            rows = con.execute(f"""
                WITH picked AS ({_STAGE_PICK})
                SELECT e.entity_type, e.entity_id, e.anime_id, e.char_id, e.title AS title_raw,
                       e.rank, e.score, e.rank_delta, e.score_change_pct, e.flags_json,
                       e.season_pct, e.video_count, e.up_count, coalesce(e.ip_id,a.ip_id) AS ip_id,
                       a.bgm_id, a.name_cn,
                       CASE WHEN e.entity_type='anime' THEN a.cover_url ELSE ch.cover_url END AS cover_url,
                       coalesce(a.name_cn,a.name_jp,'') AS anime_raw,
                       a.airing_status, a.season, a.mal_id, a.start_date, a.end_date,
                       l.status AS seq_status, l.s2_announce_date, {_CURVE_SELECT}, {_provenance(con)}
                FROM picked e LEFT JOIN anime a ON a.anime_id=e.anime_id
                LEFT JOIN character ch ON ch.char_id=e.char_id
                LEFT JOIN sequel_label l ON l.anime_id=e.anime_id
                LEFT JOIN curve_snapshot c ON c.anime_id=e.anime_id AND c.as_of=:day
                    AND c.model_version=:version AND e.entity_type='anime'
                ORDER BY e.entity_type, e.rank
            """, dict(rid=rid, limit=limit, day=day, version=version))
            for raw in rows:
                row = _decode(raw)
                kind, value = row["entity_type"], row["score"]
                dist = scores[kind]
                # Same zero-based midrank as _history(), including ties and singleton boards.
                row["historyPct"] = 1.0 if len(dist) == 1 else (
                    (bisect_left(dist, value) + bisect_right(dist, value) - 1) * .5 / (len(dist) - 1))
                if kind != "anime":
                    row.update(char_raw=row["title_raw"], gender="M" if kind == "char_m" else "F")
                row["top_videos"] = []
                selected[kind, row["entity_id"]] = row
                groups[_STAGE_KINDS[kind]].append(row)

            marks = ",".join("(?,?)" for _ in selected)
            args = [field for pair in selected for field in pair]
            for video in con.execute(f"""
                WITH wanted(kind,id) AS (VALUES {marks})
                SELECT v.* FROM wanted w CROSS JOIN ranking_top_video v
                WHERE v.run_id=? AND v.entity_type=w.kind AND v.entity_id=w.id AND v.position<=3
                ORDER BY v.position
            """, (*args, rid)):
                evidence = selected[video["entity_type"], str(video["entity_id"])]["top_videos"]
                if len(evidence) < 3:
                    evidence.append(dict(video))
            return dict(season=run["season"], seasons=[r["season"] for r in seasonal], board_id=rid,
                        period=period, has_weekly=bool(weekly),
                        captured_at=run["as_of"], curve_as_of=day, curve_model_version=version,
                        counts=counts, **groups)

    def list_seasons(self, period: str = "seasonal") -> list[dict]:
        with read_only(self.db_path) as con:
            return _rows(con, _V2_BOARDS + " ORDER BY season DESC", (period,))

    def list_weekly_runs(self, season: str | None = None, limit: int = 20) -> list[dict]:
        with read_only(self.db_path) as con:
            return [_decode(r) for r in con.execute(_RUNS + """
                WHERE period_type='weekly' AND status<>'draft' AND (? IS NULL OR season=?)
                ORDER BY as_of DESC,run_id DESC LIMIT ?
            """, (season, season_key(season) if season else None, max(0, limit)))]

    def get_boards(self, season: str, period: str = "seasonal") -> dict | None:
        """同一读快照中选定版本，历史百分位仅在同周期、同榜种内计算。"""
        if period not in ("seasonal", "weekly"):
            raise ValueError(period)
        key = season_key(season)
        with read_only(self.db_path) as con:
            run = con.execute(_RUNS + """
                WHERE season=? AND period_type=? AND is_current=1 AND status<>'draft'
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
            # 与榜单行使用同一读事务，避免快照更新时标错模型批次。
            batch = con.execute(_LATEST).fetchone()
            return dict(_decode(run), curve_as_of=batch[0] if batch else None,
                        curve_model_version=batch[1] if batch else None,
                        board_id=rid, captured_at=run["as_of"], indexed_at=run["created_at"],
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
        with read_only(self.db_path) as con:
            return _history(con, "anime", "r.bgm_id=?", (bgm_id,), period)

    def get_ip_history(self, ip_id: str, period: str = "seasonal") -> list[dict]:
        """按季度、名次返回该 IP 下各番剧的榜单记录。"""
        with read_only(self.db_path) as con:
            return _history(con, "anime", "r.ip_id=?", (ip_id,), period)

    def get_char_history(self, char_id: int, period: str = "seasonal") -> list[dict]:
        with read_only(self.db_path) as con:
            rows = _history(con, "char", "r.char_id=?", (char_id,), period)
            # Keep the evidence and ranking rows on the same read transaction.
            by_run = {(r["board_id"], "char_m" if r["gender"] == "M" else "char_f"): r for r in rows}
            for row in rows:
                row["top_videos"] = []
            for video in con.execute("""
                SELECT v.* FROM ranking_run b JOIN ranking_top_video v USING(run_id)
                WHERE b.period_type=? AND b.is_current=1 AND b.status<>'draft'
                  AND v.entity_type IN ('char_m','char_f') AND v.entity_id=?
                ORDER BY v.run_id, v.position
            """, (period, char_id)):
                target = by_run.get((video["run_id"], video["entity_type"]))
                if target is not None and len(target["top_videos"]) < 3:
                    target["top_videos"].append(dict(video))
            return rows

    def get_anime_characters_in_boards(self, bgm_id: int, period: str = "seasonal") -> list[dict]:
        """最好名次对应的整行及历史最高分。未识别的行各自保留。"""
        with read_only(self.db_path) as con:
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
                SELECT r.char_id, r.bgm_id, r.ip_id, char_raw, anime_raw, r.gender, match_status,
                       c.cover_url,
                       rank AS best_rank, season AS best_season, score, season_pct,
                       best_score, appearances
                FROM records r LEFT JOIN character c USING(char_id)
                WHERE position=1 ORDER BY best_rank, best_score DESC, char_raw
            """, (period, bgm_id))

    def get_anime_detail(self, bgm_id: int) -> dict | None:
        """单库详情，外部 ID 优先，未绑定 Bangumi 时允许按内部 ID 查找。"""
        with read_only(self.db_path) as con:
            row = con.execute("SELECT * FROM anime WHERE bgm_id=?", (bgm_id,)).fetchone()
            if not row:
                row = con.execute("SELECT * FROM anime WHERE anime_id=?", (bgm_id,)).fetchone()
            if not row:
                return None
            detail = dict(row)
            detail.update(load_latest_metrics(con, row["anime_id"])[0])
            return detail

    def get_curve_snapshot(self, bgm_id: int) -> dict | None:
        with read_only(self.db_path) as con:
            source = "SELECT c.*, a.bgm_id FROM curve_snapshot c JOIN anime a USING(anime_id)"
            row = con.execute(f"""
                SELECT * FROM ({source}) WHERE (as_of,model_version)=({_LATEST}) AND bgm_id=?
            """, (bgm_id,)).fetchone()
            return dict(row) if row else None

    def upsert_curve_snapshots(self, as_of: str, model_version: str, rows: list[dict], *, replace_batch=False) -> int:
        """同批同番覆盖整行，返回处理的输入行数。as_of 应使用统一 ISO 格式。"""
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
        with open_v2(self.db_path) as con:
            con.execute("BEGIN IMMEDIATE")
            missing = {row["bgm_id"] for row in rows if row.get("anime_id") is None}
            ids = {bid: (aid, ip) for bid, aid, ip in con.execute("""
                SELECT bgm_id, anime_id, ip_id FROM anime WHERE bgm_id IN (SELECT value FROM json_each(?))
            """, (json.dumps(list(missing)),))} if missing else {}
            if replace_batch:
                con.execute("INSERT OR REPLACE INTO schema_meta(key,value) VALUES ('curve_active_version',?)",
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

    def get_latest_curve_meta(self) -> tuple[str, str] | None:
        with read_only(self.db_path) as con:
            row = con.execute(_LATEST).fetchone()
            return tuple(row) if row else None

    def get_golden_windows(self, limit: int = 30) -> list[dict]:
        """最新批次中未官宣且有窗口概率的番，附最近一次上榜信息。"""
        if limit <= 0:
            return []
        with read_only(self.db_path) as con:
            source = "SELECT c.*, a.bgm_id FROM curve_snapshot c JOIN anime a USING(anime_id)"
            has_source = any(r[1] == "prediction_source" for r in con.execute("PRAGMA table_info(curve_snapshot)"))
            model_only = "AND c.prediction_source IS NOT 'prior_only'" if has_source else ""
            return _rows(con, f"""
                WITH latest AS ({_LATEST}),
                windows AS (
                    SELECT c.* FROM ({source}) c JOIN latest USING(as_of, model_version)
                    WHERE c.status='pending' AND c.announced=0 AND c.window_prob BETWEEN 0 AND 1
                      {model_only}
                      AND date(c.window_start) > date(c.as_of)
                      AND date(c.window_end) >= date(c.window_start)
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
