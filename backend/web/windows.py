"""以今日仍未官宣为条件，计算未来各区间的官宣概率。"""
from __future__ import annotations

from datetime import date, timedelta
from threading import Lock

import numpy as np

from kizashi.inference import build
from kizashi.version import MODEL_NAME
from backend.heat_index.repository import HeatIndexRepository
from backend.lib import timeutil

from .shared import database

_sync_lock = Lock()


def forecast(today, survival, p_remain):
    # S[0] 是今日收盘，(0, 30] 是明日起的 30 个日历日。
    scale = p_remain / survival[0] if survival[0] else 0.0
    mass = np.clip((survival[:-30] - survival[30:]) * scale, 0, 1)
    best = int(np.argmax(mass))
    return dict(p_remain=float(p_remain), p_next_30=float(mass[0]),
                p_next_90=float(np.clip((survival[0] - survival[90]) * scale, 0, 1)),
                window_start=(today + timedelta(days=best + 1)).isoformat(),
                window_end=(today + timedelta(days=best + 30)).isoformat(),
                window_prob=float(mass[best]))


def _current_prior(row, curve, p, start, length, span):
    """沿用 build.compute 的 logit 插值，已播完的作品无需重算播出路径。"""
    base = np.log(curve.u0 / (1 - curve.u0))
    end = np.clip(p, build.P_MIN, build.P_LOGIT_MAX)
    delta = np.log(end / (1 - end)) - base
    if abs(delta) < build.EA_MIN:
        delta = build.EA_MIN if delta >= 0 else -build.EA_MIN
    weight = 1.0
    if span < length:
        job = (row["mal_id"], start.toordinal(), float(length), float(base), float(delta))
        weights = build._weights([job], workers=1)[0]
        if max(0, span) < len(weights):
            weight = weights[max(0, span)]
    return float(build._sigmoid(base + weight * delta))


def _snapshots(repo, today):
    from kizashi.inference import shape as curve_io

    rows = build.load_rows(repo.anime_db)
    if not rows:
        return []
    curve = curve_io.load(build.MODEL_PATH)
    seq, modifiers = build.load_seq(with_modifiers=True)
    with database(repo.anime_db) as con:
        ips = dict(con.execute("SELECT bgm_id, ip_id FROM anime"))
    out = []
    for row in rows:
        bid = row["bgm_id"]
        ad = row["s2_announce_date"]
        announced = bool(ad and ad <= today.isoformat())
        status = "announced" if announced else (
            "completed" if row["status"] == "completed" else "pending")
        p = float(seq.get(row["mal_id"], curve.u0))
        item = dict(bgm_id=bid, ip_id=ips.get(bid), status=status, announced=int(announced),
                    announce_date=ad if announced else None, p_total=p)
        out.append(item)
        if announced:
            continue
        start = date.fromisoformat(row["start_date"])
        length = max(0, (date.fromisoformat(row["end_date"]) - start).days)
        span = (today - start).days
        # 每行只保留 366 个边界值，尚未开播的日期补 1。
        days = np.maximum(0, np.arange(366) + span)
        z = [modifiers.get(row["mal_id"])]
        s = build.remain_share(curve, np.array([length], float), int(days[-1]), z=z)[0, days]
        prior = _current_prior(row, curve, p, start, length, span)
        remain = prior * s[0] / max(1 - prior + prior * s[0], 1e-12)
        item.update(forecast(today, s, remain))
    return out


def sync_curve_snapshots(repo: HeatIndexRepository, *, today=None) -> dict:
    day = date.fromisoformat(str(today or timeutil.today())[:10])
    with _sync_lock:
        rows = _snapshots(repo, day)
        count = repo.upsert_curve_snapshots(day.isoformat(), MODEL_NAME, rows)
    return dict(as_of=day.isoformat(), model_version=MODEL_NAME, count=count)
