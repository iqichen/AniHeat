# -*- coding: utf-8 -*-
"""续作曲线全量计算 + 训练表读取。结果写成缓存文件，service.py 读。

  python -m kizashi.inference.build                     # 今日 = 北京时间日历日
  python -m kizashi.inference.build --today 2026-09-29  # 固定今日，校验用

只有一个模型：续作模型（kizashi/weights/<MODEL_NAME>.pkl，legacy_seq 训练），给每部番最终出续作的概率 p（不限时间，不封顶）。
时间用固定或条件曲线（kizashi/weights/shape.pkl，见 shape.py），把 p 摊到每一天：
  S(t) = 完结后全部宣布质量还在 t 之后的份额：完结前 = 1；完结后两年内 (1−LATE_SHARE) 按时间曲线分布，
         两年后 LATE_SHARE 按指数长尾（均值 LATE_MEAN_DAYS 天）衰减。
  当前剩余 p(t) = u·S / (1 − u + u·S)。完结后 u = p，播出期间 u = sigmoid(ef + w·ea)，
  w 按 paths.airing_weight 的台阶从 0 走到完结日的 1（ef = logit(u0)，ea = logit(p) − ef），播出期有起伏是故意的展示效果，起伏收窄到 35%（见 paths.NARROW），不截顶。
  续作概率 = p；排名按 p 排（1 最高），已完结（completed）的番不排，excluded 照排。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import pickle
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np

from backend.lib.db import ANIME_DB, ensure_parent   # -m kizashi.inference.build 时项目目录在 sys.path 上
from kizashi.version import MODEL_NAME as SEQ_MODEL_NAME  # 唯一定义在 version.py

WEIGHTS = Path(__file__).resolve().parents[1] / "weights"
MODEL_PATH = os.path.join(WEIGHTS, "shape.pkl")   # 时间曲线参数
SEQ_PATH = os.path.join(WEIGHTS, f"{SEQ_MODEL_NAME}.pkl")
# 缓存格式或算法改了就换这个（它是缓存 key 的一部分）
ENGINE_VERSION = "kizashi2.0-condcurve-r1"
# 长尾：训练集 249 部续作中 29 部在完结 2 年后才宣布（11.6%），超出 2 年的天数指数拟合均值 540 天
LATE_SHARE = 29 / 249
LATE_MEAN_DAYS = 540.0
SEQ_WIN = 730
P_MIN, P_LOGIT_MAX = 0.002, 0.9999   # 只为算 logit 时防 0/1；显示的续作概率不截
EA_MIN = 1e-3  # paths 里要除以 eta_a，不能是 0
YEAR_DAYS = 365
MIN_HORIZON = 4000


def _sigmoid(x):
    return 1.0 / (1.0 + np.exp(-x))


def load_seq(path=SEQ_PATH, *, with_modifiers=False):
    """默认只返回概率表，推理时可同时读取按 MAL ID 索引的条件特征。"""
    if not path or not os.path.isfile(path):
        return ({}, {}) if with_modifiers else {}
    with open(path, "rb") as fh:
        pkg = pickle.load(fh)
    if pkg.get("kind") not in ("c8", "seq") or int(pkg.get("win", 0)) != SEQ_WIN:
        raise ValueError(f"续作概率模型包不对：{pkg.get('kind')} win={pkg.get('win')}")
    seq = {int(k): float(v) for k, v in pkg["p2"].items()}
    if with_modifiers:
        return seq, {int(k): v for k, v in pkg.get("modifiers", {}).items()}
    return seq


def frame(rows, today=None):
    """曲线要用的列：sd/ed/ad（日期）、L（播出天数）；给了 today 再加训练用的 event/T。"""
    import pandas as pd
    df = pd.DataFrame(rows)
    df["sd"] = pd.to_datetime(df.start_date)
    df["ed"] = pd.to_datetime(df.end_date)
    df["ad"] = pd.to_datetime(df.s2_announce_date, errors="coerce")
    df["L"] = (df.ed - df.sd).dt.days.clip(lower=0)
    if today is not None:
        today = pd.Timestamp(today)
        df["event"] = df.ad.notna() & (df.ad <= today)
        observed = np.where(df.event, (df.ad - df.sd).dt.days, (today - df.sd).dt.days)
        df["T"] = np.asarray(observed, float).clip(min=0.5)
    return df.reset_index(drop=True)


def remain_share(curve, L, horizon, z=None):
    """S(t)，t = 0..horizon，每行一部番。"""
    ts = np.arange(0, horizon + 1, dtype=np.float64)
    out = np.empty((len(L), horizon + 1))
    for i in range(len(L)):
        zi = None if z is None else z[i]
        Fl, Fe = curve.cdf_at(L[i:i + 1], [L[i], L[i] + SEQ_WIN], z=zi)[0]
        Ft = curve.cdf_at(L[i:i + 1], ts, z=zi)[0]
        s = LATE_SHARE + (1.0 - LATE_SHARE) * np.clip((Fe - Ft) / max(Fe - Fl, 1e-9), 0.0, 1.0)
        late = ts > L[i] + SEQ_WIN
        s[late] = LATE_SHARE * np.exp(-(ts[late] - L[i] - SEQ_WIN) / LATE_MEAN_DAYS)
        s[ts <= L[i]] = 1.0
        out[i] = s
    return out


def _weights(jobs, workers):
    """播出期间的 w。长的先排，交错分给各进程。"""
    from .paths import airing_weights
    if workers <= 1 or len(jobs) < 16:
        return airing_weights(jobs)
    from concurrent.futures import ProcessPoolExecutor
    import multiprocessing as mp

    order = sorted(range(len(jobs)), key=lambda i: -jobs[i][2])
    n_chunks = workers * 4
    chunks = [c for c in (order[k::n_chunks] for k in range(n_chunks)) if c]
    # 这里是独立的单线程进程（serve.py 用子进程跑），Linux 上用 fork 起得快；其他平台用默认方式。
    ctx = mp.get_context("fork") if sys.platform.startswith("linux") else None
    out = [None] * len(jobs)
    with ProcessPoolExecutor(workers, mp_context=ctx) as ex:
        for idx, res in zip(chunks, ex.map(airing_weights, [[jobs[i] for i in c] for c in chunks])):
            for i, w in zip(idx, res):
                out[i] = w
    return out


def compute(today, model_path=MODEL_PATH, workers=None, seq_path=SEQ_PATH, db_path=ANIME_DB):
    """返回 {"today", "items": [...], "series": [np.float32 数组]}。items 和 series 按库里 bgm_id 顺序。"""
    import pandas as pd

    from . import shape as curve_io

    today = pd.Timestamp(today).normalize()
    rows = load_rows(db_path)
    curve = curve_io.load(model_path)
    df = frame(rows)
    L = df["L"].to_numpy(np.float64)
    spans = np.maximum((today - df["sd"]).dt.days.to_numpy(np.int64), 0)
    horizon = int(max(MIN_HORIZON, int(spans.max()) + YEAR_DAYS + 1))
    ids = df["mal_id"].to_numpy(np.int64)
    seq, modifiers = load_seq(seq_path, with_modifiers=True)
    surv = remain_share(curve, L, horizon, z=[modifiers.get(int(m)) for m in ids])
    p_total = np.array([seq.get(int(m), curve.u0) for m in ids], np.float64)
    ef = np.full(len(ids), np.log(curve.u0 / (1 - curve.u0)))
    u_end = np.clip(p_total, P_MIN, P_LOGIT_MAX)
    ea = np.log(u_end / (1.0 - u_end)) - ef
    ea = np.where(np.abs(ea) >= EA_MIN, ea, np.where(ea >= 0, EA_MIN, -EA_MIN))
    ords = [int(t.toordinal()) for t in df["sd"]]
    jobs = [(int(ids[i]), ords[i], float(L[i]), float(ef[i]), float(ea[i])) for i in range(len(rows))]
    air = _weights(jobs, workers if workers is not None else min(8, os.cpu_count() or 1))

    items, series = [], []
    for i, row in enumerate(rows):
        span = int(spans[i])
        w = np.ones(span + 1)
        k = min(air[i].size, span + 1)
        w[:k] = air[i][:k]
        u = _sigmoid(ef[i] + w * ea[i])
        s = surv[i, : span + 1]
        p = u * s / np.clip(1.0 - u + u * s, 1e-12, None)
        start = df["sd"].iloc[i]
        ad = df["ad"].iloc[i]
        announced = bool(pd.notna(ad) and ad <= today)
        items.append({
            "bgm_id": int(row["bgm_id"]),
            "mal_id": int(row["mal_id"]),
            "name_cn": row.get("name_cn") or None,
            "name_jp": row.get("name_jp") or None,
            "year": int(start.year),
            "start_date": str(row["start_date"])[:10],
            "end_date": str(row["end_date"])[:10] if row.get("end_date") else None,
            "announced": announced,
            "announce_date": str(row["s2_announce_date"])[:10] if announced else None,
            "today_day": span,
            "end_day": int(min(max(int(L[i]), 0), span)),
            "announce_day": int((ad - start).days) if announced else None,
            "p_start": float(p[0]),
            "p_total": float(p_total[i]),                       # 续作概率
            "p_remain": None if announced else float(p[-1]),    # 当前剩余（今日）
        })
        series.append(p.astype(np.float32))
    # 排名：已完结（completed 且没宣布）不参与；excluded 只是不进训练，照常排名
    ranked = [j for j, r in enumerate(rows) if not (r.get("status") == "completed" and not items[j]["announced"])]
    for j in range(len(items)):
        items[j]["rank"] = None
    for rank, j in enumerate(sorted(ranked, key=lambda j: (-items[j]["p_total"], j)), 1):
        items[j]["rank"] = rank
    return {"today": str(today.date()), "items": items, "series": series, "ranked": len(ranked), "seq_hits": sum(int(m) in seq for m in ids)}


def save(result, path, meta):
    result = dict(result, **meta)
    tmp = ensure_parent(path) + ".tmp"
    with open(tmp, "wb") as fh:
        pickle.dump(result, fh, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description="全量计算续作曲线")
    ap.add_argument("--today", help="YYYY-MM-DD，默认北京时间今日")
    ap.add_argument("--db", default=ANIME_DB)
    ap.add_argument("--model", default=MODEL_PATH, help="时间曲线参数 shape.pkl")
    ap.add_argument("--seq", default=SEQ_PATH, help="续作概率表")
    ap.add_argument("--out", help="缓存文件路径")
    ap.add_argument("--key", default="", help="写进缓存的指纹")
    ap.add_argument("--workers", type=int, default=None)
    args = ap.parse_args(argv)
    if args.today:
        today = datetime.date.fromisoformat(args.today)
    else:
        from backend.lib import timeutil
        today = timeutil.today()
    t0 = time.time()
    result = compute(today, args.model, args.workers, args.seq, args.db)
    took = time.time() - t0
    print(f"[续作曲线] {len(result['items'])} 部（续作概率 {result['seq_hits']} 部），今日 {result['today']}，用时 {took:.1f} 秒", flush=True)
    if args.out:
        save(result, args.out, {"key": args.key, "seconds": round(took, 2),
                                "computed_at": int(time.time()), "engine": ENGINE_VERSION})
    return result


# ===== 曲线与训练输入


def _list(text):
    try:
        v = json.loads(text) if text else []
    except ValueError:
        return []
    return v if isinstance(v, list) else []


def _curve_row(row):
    return {
        "bgm_id": int(row["bgm_id"]), "mal_id": int(row["mal_id"]),
        "name_jp": row["name_jp"], "name_cn": row["name_cn"],
        "s2_announce_date": (row["s2_announce_date"] or "")[:10] or None,
        "start_date": row["start_date"][:10], "end_date": row["end_date"][:10],
        "status": row["status"],
    }


def load_rows(db_path=ANIME_DB):
    """按 Bangumi ID 输出曲线输入。外部 ID 尚未绑定的作品留在 V2 查询层。"""
    from backend.lib import db
    from backend.db_v2.kizashi_queries import load_kizashi_inference_rows

    with db.read_only(db_path, rows=True) as con:
        if db.is_v2(con):
            rows = load_kizashi_inference_rows(con)
        else:
            rows = con.execute("""
                SELECT m.bgm_id, m.mal_id, a.name_jp, a.name_cn, m.s2_announce_date,
                       m.start_date, m.end_date, m.status
                FROM model_train m LEFT JOIN anime a ON a.bgm_id=m.bgm_id
                WHERE m.mal_id IS NOT NULL AND m.start_date IS NOT NULL AND m.end_date IS NOT NULL
                ORDER BY m.bgm_id
            """)
        return [_curve_row(r) for r in rows if r["bgm_id"] is not None]


def load_train_rows(db_path=ANIME_DB):
    """训练用（legacy_seq / legacy_shape），保留原有字段名、类型和默认值。"""
    from backend.lib import db
    from backend.db_v2.kizashi_queries import load_kizashi_training_rows

    with db.read_only(db_path, rows=True) as con:
        if db.is_v2(con):
            rows = load_kizashi_training_rows(con)
        else:
            rows = con.execute("""
                SELECT m.bgm_id, m.mal_id, a.name_jp, a.name_cn, m.anime_drive, m.s2_announce_date,
                       m.mal_members, m.mal_score, m.start_date, m.end_date,
                       coalesce(m.source_type, i.source_type) AS source_type,
                       m.studio, m.streaming, m.tags, m.pixiv_illusts, m.status, m.bili_heat
                FROM model_train m LEFT JOIN ip i ON i.ip_id=m.ip_id
                LEFT JOIN anime a ON a.bgm_id=m.bgm_id ORDER BY m.bgm_id
            """)
        result = []
        for r in rows:
            if any(r[k] is None for k in ("bgm_id", "mal_id", "start_date", "end_date")):
                continue
            result.append({
                **_curve_row(r),
                "anime_drive": r["anime_drive"] or "C",
                "mal_member": int(r["mal_members"] or 0), "mal_score": r["mal_score"],
                "source": r["source_type"] or "",
                "studio": [s.strip() for s in (r["studio"] or "").split("、") if s.strip()],
                "streaming": _list(r["streaming"]), "tags": _list(r["tags"]),
                "pixiv_illusts": int(r["pixiv_illusts"] or 0),
                "bili_heat": float(r["bili_heat"] or 0),
            })
        return result


def rows_digest(db_path=ANIME_DB):
    """真正影响计算结果的列的指纹：开播/完结/宣布日（曲线）、mal_id（查续作概率）、status（排名）。
    其他列（评分、Pixiv、标签等）只在重训续作模型时用，改了不重算；页面上显示的库字段 service 会直接刷新。"""
    cols = ("bgm_id", "mal_id", "start_date", "end_date", "s2_announce_date", "status")
    keep = [[r[k] for k in cols] for r in load_rows(db_path)]  # 曲线用的行
    data = json.dumps(keep, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()[:16]


if __name__ == "__main__":
    main()
