"""跨库榜单与预测查询。榜单使用各季当前版本，预测统一取最新一批。"""
from __future__ import annotations

import json
import os
from bisect import bisect_left, bisect_right
from contextlib import contextmanager
from pathlib import Path

from anidb import CATALOG, HEAT
from backend.db_v2.catalog import resolve_ids
from backend.db_v2.metrics import load_latest_metrics
from backend.db_v2.v2_schema import season_key
from backend.heat.schema import read_only
from backend.lib import db, timeutil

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
# Use the (as_of, model_version, anime_id) index twice: the last available
# version for this day, then the explicitly selected version if it exists.
_LATEST = """
    SELECT chosen_day AS as_of, coalesce((
        SELECT model_version FROM curve_snapshot
        WHERE as_of=chosen_day AND model_version=(SELECT value FROM echo_meta WHERE key='curve_active_version')
        LIMIT 1
    ), fallback) AS model_version
    FROM (
        SELECT as_of AS chosen_day, model_version AS fallback FROM curve_snapshot
        WHERE as_of=coalesce((SELECT value FROM echo_meta WHERE key='active_day'),
                             (SELECT max(as_of) FROM curve_snapshot))
        ORDER BY model_version DESC LIMIT 1
    )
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


def file_stamp(path):
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return None
    # Atomic restoration can preserve both the previous size and its timestamp.
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size


def latest_curve_meta(con) -> tuple[str, str] | None:
    """在调用方的读事务内选取发布批次，供列表和详情核对。"""
    row = con.execute(_LATEST).fetchone()
    return tuple(row) if row else None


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
               e.char_id, a.name_cn, a.cover_url,
               e.title AS char_raw, coalesce(a.name_cn,a.name_jp,'') AS anime_raw,
               CASE WHEN e.anime_id IS NULL THEN 'unresolved' ELSE 'exact' END AS match_status
        FROM ranking_run b JOIN ranking_entry e USING(run_id)
        LEFT JOIN anime a ON a.anime_id=e.anime_id
        WHERE b.period_type=? AND b.is_current=1 AND b.status<>'draft' AND {types}
    )"""


def _indexed_at(run):
    # 历史季榜的 as_of 是计分截止时间，created_at 才是本次跑榜的发布时间。
    stamp = timeutil.parse(run["created_at"])
    return timeutil.iso(stamp) if stamp else run["created_at"]


def _rows(con, sql, params=()):
    return [dict(row) for row in con.execute(sql, params)]


def _version_filter(bgm_id, anime_id):
    if (bgm_id is None) == (anime_id is None):
        raise ValueError("请指定一个版本主键或 Bangumi 编号")
    return ("r.anime_id=?", anime_id) if anime_id is not None else ("r.bgm_id=?", bgm_id)


_STAGE_KINDS = {"anime": "anime", "char_m": "male", "char_f": "female"}
_ENTITY_TYPES = {group: entity for entity, group in _STAGE_KINDS.items()}
# Each branch can stop at its own LIMIT on ix_entry_rank before any joins.
_STAGE_PICK = " UNION ALL ".join(
    f"""SELECT * FROM (SELECT * FROM ranking_entry
        WHERE run_id=:rid AND entity_type='{kind}' ORDER BY rank LIMIT :limit)"""
    for kind in _STAGE_KINDS
)


def _percentile(dist, score):
    if score is None:
        return None
    if len(dist) <= 1:
        return 1.0
    return (bisect_left(dist, score) + bisect_right(dist, score) - 1) * .5 / (len(dist) - 1)


def _counts(con, rid):
    counts = dict.fromkeys(_STAGE_KINDS.values(), 0)
    for entity, size in con.execute("""
        SELECT entity_type, count(*) FROM ranking_entry WHERE run_id=? GROUP BY entity_type
    """, (rid,)):
        counts[_STAGE_KINDS[entity]] = size
    return counts


def _history(con, scores, kind, condition, params, period, *, batch=None, covers=None):
    """仅查询所需条目，用同一读事务的已发布分布计算同分中位秩。"""
    if batch is None:
        batch = latest_curve_meta(con) or (None, None)
    params = (period, *batch, *params)
    view = _ranks(kind)
    cover_join = ""
    if kind == "all":
        details = """r.entity_type, r.entity_id, r.title_raw AS title, r.title_raw, r.gender,
                     r.char_id, r.char_raw, r.anime_raw, r.video_count, r.up_count,
                     r.rank_delta, r.score_change_pct, r.flags_json AS flags"""
        if covers == "anime":
            details += ", r.cover_url, r.name_cn"
        elif covers in ("male", "female"):
            details += ", ch.cover_url"
            cover_join = "LEFT JOIN character ch ON ch.char_id=r.char_id"
    elif kind == "anime":
        details = "r.title_raw"
    else:
        details = "r.gender, r.char_id, r.char_raw, r.anime_raw"
    # SQL 片段仅来自本模块常量，所有查询值均用参数传入。
    rows = _rows(con, f"""
        SELECT r.season, r.captured_at, r.board_id, r.rank, r.anime_id, r.bgm_id, r.ip_id,
            {details}, r.score, r.season_pct, r.match_status, r.entity_type AS distribution,
            {_CURVE_SELECT}, c.prediction_source, c.generation_id
        FROM {view} r
        {cover_join}
        LEFT JOIN curve_snapshot c ON c.as_of=? AND c.model_version=?
                                   AND c.anime_id=r.anime_id
        WHERE {condition}
        ORDER BY r.season, r.rank
    """, params)
    for row in rows:
        row["historyPct"] = _percentile(scores[row.pop("distribution")], row["score"])
        if kind != "all" and row["score"] is None:
            row["flags"] = ["BILI_BLOCKED"]
    return rows


class HeatIndexRepository:
    def __init__(self, db_path=None):
        self.db_path = Path(db_path or db.ANIME_DB)
        self._score_cache = {}

    def _score_version(self):
        # A visibility change can also change the public score distribution.
        paths = (CATALOG, HEAT) if self.db_path.resolve() == CATALOG else (self.db_path,)
        return tuple((path, file_stamp(path), file_stamp(f"{path}-wal")) for path in paths)

    @contextmanager
    def _ranking_snapshot(self):
        # Character boards can be republished under the same run_id. Capture
        # the file version before acquiring a snapshot, never just afterwards.
        version = self._score_version()
        with read_only(self.db_path) as con:
            yield con, version

    def _scores(self, con, period, version, runs=None):
        if runs is None:
            runs = con.execute("""
                SELECT run_id FROM ranking_run
                WHERE period_type=? AND is_current=1 AND status<>'draft'
            """, (period,))
        key = (version, tuple(sorted(r["run_id"] for r in runs)))
        previous, scores = self._score_cache.get(period, (None, None))
        if previous != key or version != self._score_version():
            # Read numeric scores from each indexed (run_id, entity_type) range
            # without transferring or decoding thousands of duplicate type strings.
            sql = """
                SELECT e.score FROM ranking_run b JOIN ranking_entry e USING(run_id)
                WHERE b.period_type=? AND b.is_current=1 AND b.status<>'draft' AND e.entity_type=?
            """
            scores = {kind: sorted(row[0] for row in con.execute(sql, (period, kind)) if row[0] is not None)
                      for kind in _STAGE_KINDS}
            if version == self._score_version():
                self._score_cache[period] = (key, scores)
        return scores

    def get_stage(self, season: str | None = None, period: str = "seasonal", *, limit: int = 15) -> dict | None:
        """One read transaction for the active quarters, bounded rows, forecasts and evidence."""
        if period not in ("seasonal", "weekly"):
            raise ValueError(period)
        if not 1 <= limit <= 15:
            raise ValueError("舞台每榜仅支持 1 至 15 条")
        with self._ranking_snapshot() as (con, revision):
            runs = con.execute("""
                SELECT b.run_id, b.season, b.as_of, b.created_at, b.period_type FROM ranking_run b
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
            counts = _counts(con, rid)

            day, version = latest_curve_meta(con) or (None, None)
            scores = self._scores(con, period, revision, weekly if period == "weekly" else seasonal)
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
                       l.status AS seq_status, l.s2_announce_date, {_CURVE_SELECT}, c.prediction_source, c.generation_id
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
                row["historyPct"] = _percentile(dist, value)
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
                        captured_at=run["as_of"], indexed_at=_indexed_at(run),
                        curve_as_of=day, curve_model_version=version,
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
        return self._read_boards(season, period)

    def _read_boards(self, season, period, *, group=None, with_covers=False):
        """同一读快照中选定版本，历史百分位仅在同周期、同榜种内计算。"""
        if period not in ("seasonal", "weekly"):
            raise ValueError(period)
        key = season_key(season)
        with self._ranking_snapshot() as (con, revision):
            run = con.execute(_RUNS + """
                WHERE season=? AND period_type=? AND is_current=1 AND status<>'draft'
            """, (key, period)).fetchone()
            if not run:
                return None
            rid = run["run_id"]
            groups = {name: [] for name in _STAGE_KINDS.values()}
            # 单榜只读取所选类型的条目和投稿，另外两榜只计数。
            args = (rid,)
            condition = "r.board_id=?"
            video_sql = "SELECT * FROM ranking_top_video WHERE run_id=?"
            if group is not None:
                condition += " AND r.entity_type=?"
                video_sql += " AND entity_type=?"
                args = (rid, _ENTITY_TYPES[group])
            evidence = {}
            for video in con.execute(video_sql + " ORDER BY entity_type, entity_id, position", args):
                evidence.setdefault((video["entity_type"], str(video["entity_id"])), []).append(dict(video))
            batch = latest_curve_meta(con) or (None, None)
            for entry in _history(con, self._scores(con, period, revision), "all", condition, args, period,
                                  batch=batch, covers=group if with_covers else None):
                entry["flags"] = json.loads(entry["flags"])
                entry["run_id"] = rid
                entry["top_videos"] = evidence.get((entry["entity_type"], entry["entity_id"]), [])
                name = _STAGE_KINDS[entry["entity_type"]]
                if name == "anime":
                    for field in ("gender", "char_id", "char_raw", "anime_raw"):
                        entry.pop(field)
                else:
                    entry.pop("title_raw")
                groups[name].append(entry)
            counts = _counts(con, rid) if group is not None else {k: len(v) for k, v in groups.items()}
            return dict(_decode(run), curve_as_of=batch[0], curve_model_version=batch[1],
                        board_id=rid, captured_at=run["as_of"], indexed_at=_indexed_at(run),
                        **groups, **{f"{k}_count": size for k, size in counts.items()})

    def get_board(self, season: str, board_type: str = "anime", period: str = "seasonal",
                  *, with_covers: bool = False) -> dict | None:
        key = board_type.lower()
        if key not in _TYPES:
            raise ValueError(f"未知榜单类型 {board_type}")
        board = self._read_boards(season, period, group=_TYPES[key], with_covers=with_covers)
        if not board:
            return None
        rows = board[_TYPES[key]]
        for group in ("anime", "male", "female"):
            del board[group]
        return dict(board, board_type=board_type, rows=rows)

    def get_anime_history(self, bgm_id: int | None = None, period: str = "seasonal", *,
                          anime_id: int | None = None) -> list[dict]:
        where, key = _version_filter(bgm_id, anime_id)
        with self._ranking_snapshot() as (con, revision):
            return _history(con, self._scores(con, period, revision), "anime", where, (key,), period)

    def get_ip_history(self, ip_id: str, period: str = "seasonal") -> list[dict]:
        """按季度、名次返回该 IP 下各番剧的榜单记录。"""
        with self._ranking_snapshot() as (con, revision):
            return _history(con, self._scores(con, period, revision), "anime", "r.ip_id=?", (ip_id,), period)

    def get_char_history(self, char_id: int, period: str = "seasonal") -> list[dict]:
        with self._ranking_snapshot() as (con, revision):
            rows = _history(con, self._scores(con, period, revision), "char", "r.char_id=?", (char_id,), period)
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

    def get_anime_characters_in_boards(self, bgm_id: int | None = None, period: str = "seasonal", *,
                                       anime_id: int | None = None) -> list[dict]:
        """最好名次对应的整行及历史最高分。未识别的行各自保留。"""
        where, key = _version_filter(bgm_id, anime_id)
        with read_only(self.db_path) as con:
            return _rows(con, f"""
                WITH records AS (
                    SELECT r.*, max(score) OVER entity AS best_score,
                        count(*) OVER entity AS appearances,
                        row_number() OVER (
                            entity ORDER BY rank, score DESC, season DESC, gender
                        ) AS position
                    FROM {_ranks("char")} r WHERE {where}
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
            """, (period, key))

    def get_anime_detail(self, bgm_id: int) -> dict | None:
        """链接优先指向 Bangumi。内部编号回退仅兼容真正未绑定的版本。"""
        with read_only(self.db_path) as con:
            owners = resolve_ids(con, "anime", "bgm", bgm_id)
            if len(owners) > 1:
                return None
            # Resolve against the full catalog first, then enforce AniHeat scope.
            # A blocked external owner must not redirect to a different local ID.
            if owners:
                row = con.execute("SELECT * FROM anime WHERE anime_id=?", (owners[0],)).fetchone()
            else:
                row = con.execute("SELECT * FROM anime WHERE anime_id=? AND bgm_id IS NULL",
                                  (bgm_id,)).fetchone()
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

    def get_latest_curve_meta(self) -> tuple[str, str] | None:
        with read_only(self.db_path) as con:
            return latest_curve_meta(con)

    def get_golden_windows(self, limit: int = 30) -> list[dict]:
        """最新批次中未官宣且有窗口概率的番，附最近一次上榜信息。"""
        if limit <= 0:
            return []
        with read_only(self.db_path) as con:
            source = "SELECT c.*, a.bgm_id FROM curve_snapshot c JOIN anime a USING(anime_id)"
            return _rows(con, f"""
                WITH latest AS ({_LATEST}),
                windows AS (
                    SELECT c.* FROM ({source}) c JOIN latest USING(as_of, model_version)
                    WHERE c.status='pending' AND c.announced=0 AND c.window_prob BETWEEN 0 AND 1
                      AND c.prediction_source IS NOT 'prior_only'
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
