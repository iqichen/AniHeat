"""Read only the data published by AniEcho. No model code runs here."""
from datetime import datetime
import json
import logging
import math
import zlib

from backend.heat_index.repository import latest_curve_meta
from backend.lib import manual_lists
from .shared import database, fail, repo


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite prediction")
    return number


def _object(raw, *, compressed=False):
    try:
        if compressed:
            raw = zlib.decompress(raw)
        value = json.loads(raw, parse_constant=_finite, parse_float=_finite)
    except (zlib.error, ValueError, TypeError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def model_info():
    with database(repo.db_path) as con:
        row = con.execute("SELECT value FROM echo_meta WHERE key='model'").fetchone()
    if row:
        model = _object(row[0])
        if model:
            return model
        logging.warning("AniEcho 模型说明无法解析")
    return {"name": "Kizashi"}


def same_batch(detail, summary):
    """Also check the profile's earlier snapshot if a republication occurred mid-request."""
    if detail.get("generation_id") != summary["generation_id"]:
        return False
    if detail.get("model_version", summary["model_version"]) != summary["model_version"]:
        return False
    day = detail.get("as_of") or detail.get("today")
    if day is None or day == summary["as_of"]:
        return True
    # Older exports sometimes include a time in the day field.
    try:
        return datetime.fromisoformat(day).date() == datetime.fromisoformat(summary["as_of"]).date()
    except (TypeError, ValueError):
        return False


def _valid_detail(body, bgm_id, summary):
    if not body or body.get("bgm_id") != bgm_id or not same_batch(body, summary):
        return False
    # A legacy detail without a generation needs at least a verifiable day and model.
    if not body.get("generation_id") and not (
            body.get("model_version") and (body.get("as_of") or body.get("today"))):
        return False
    series = body.get("series")
    return (isinstance(series, dict) and isinstance(series.get("day"), list)
            and isinstance(series.get("p"), list) and len(series["day"]) == len(series["p"]))


class PublishedCurves:
    def status(self):
        batch = repo.get_latest_curve_meta()
        return dict(as_of=batch[0], model_version=batch[1]) if batch else None

    def detail_payload(self, bgm_id, *, require_batch=False):
        with database(repo.db_path) as con:
            # Resolve the batch, summary and optional detail in one read transaction.
            con.execute("BEGIN")
            batch = latest_curve_meta(con)
            if not batch:
                if require_batch:
                    fail(503, "curve_unavailable", "AniEcho 尚未发布预测")
                return None
            if not 0 < bgm_id < 2**63 or not con.execute("PRAGMA table_info(curve_detail)").fetchone():
                return None
            row = con.execute("""
                SELECT d.payload, c.as_of, c.model_version, c.generation_id,
                       (SELECT value FROM echo_meta WHERE key='generation') AS active_generation
                FROM curve_detail d JOIN anime a USING(bgm_id) JOIN curve_snapshot c USING(anime_id)
                WHERE d.bgm_id=? AND c.as_of=? AND c.model_version=?
            """, (bgm_id, *batch)).fetchone()
        if not row:
            return None
        body = _object(row["payload"], compressed=True)
        if ((row["active_generation"] and row["generation_id"] != row["active_generation"])
                or not _valid_detail(body, bgm_id, row)):
            logging.warning("AniEcho 曲线损坏或批次不一致，bgm_id=%s", bgm_id)
            return None
        status = manual_lists.ban_status(bgm_id)
        body.update(ban_status=status, ban_label=manual_lists.ban_label(status))
        return body


service = PublishedCurves()
