# -*- coding: utf-8 -*-
"""拟合共用时间曲线的 5 个参数（离线工具，要 scipy；不是第二个模型，不用番剧特征）。

  python -m kizashi.training.legacy_shape      # 在项目目录下跑，写 kizashi/weights/shape.pkl

- 训练集：sequel_label 去掉 excluded / completed，先估长尾，再去掉完结 2 年后才宣布的番。
- 拟合时每部番的高度 H = p / F(完结+730 天)，p 取续作模型的概率，所以要先跑 legacy_seq。
- 似然按周：宣布的番取宣布日 ±3.5 天的质量，没宣布的取到今日还没宣布的概率；完结 bump 权重 q 加先验 logit≈1.1(sd 0.3)。
"""
from __future__ import annotations

import argparse
import os
import pickle

import numpy as np

from backend.lib import timeutil
from backend.lib.db import ensure_parent

from ..inference.build import ANIME_DB, MODEL_PATH, SEQ_WIN, frame, load_train_rows, load_seq
from ..inference.shape import shape_cdf
from .tail import estimate_tail

CUTOFF_DAYS = SEQ_WIN
Q_PRIOR = (1.1, 0.3)   # 完结 bump 权重 logit 先验（sigmoid(1.1)≈0.75），sd


def train_rows(rows):
    return [r for r in rows if r["status"] not in ("excluded", "completed")]


def cut(df):
    """去掉完结 2 年后才宣布的。"""
    return df[~(df.event & ((df["T"] - df.L) > CUTOFF_DAYS))].reset_index(drop=True)


def fixed_height(th, P, L):
    return np.clip(P / np.maximum(shape_cdf(th, L, L + SEQ_WIN), 1e-3), 0, 0.999)


def fit_fixed(df, P):
    from scipy.optimize import minimize
    T, L, e = df["T"].to_numpy(float), df.L.to_numpy(float), df.event.to_numpy(bool)

    def nll(th):
        H = fixed_height(th, P, L)
        C = lambda t: H * shape_cdf(th, L, t)
        pe = C(T + 3.5) - C(np.maximum(T - 3.5, 0))
        ll = np.where(e, np.log(np.maximum(pe, 1e-12)), np.log(np.maximum(1 - C(T), 1e-12)))
        return -ll.sum() + 0.5 * ((th[0] - Q_PRIOR[0]) / Q_PRIOR[1]) ** 2
    x0 = np.array([1.1, 30, np.log(30), np.log(400), 0.0])
    best = None
    for s in (x0, x0 + np.array([0, -20, 0, 1, 0])):
        r = minimize(nll, s, method="Nelder-Mead", options={"maxiter": 6000, "xatol": 1e-4, "fatol": 1e-4})
        if best is None or r.fun < best.fun:
            best = r
    return best.x, -best.fun / len(df)


def train_fixed(rows, today):
    full = frame(rows, today)
    tail = estimate_tail(full, today)
    df = cut(full)
    seq = load_seq()
    P = np.array([seq.get(int(m), np.nan) if m == m else np.nan for m in df.mal_id])
    P = np.clip(np.where(np.isnan(P), np.nanmedian(P), P), 1e-3, 0.999)
    th, ll = fit_fixed(df, P)
    return {"kind": "fixed", "theta": [float(x) for x in th], "u0": float(np.median(P)),
            "trained_at": timeutil.iso(), "n": len(df), "loglik": ll, **tail._asdict()}


def main(argv=None):
    ap = argparse.ArgumentParser(description="拟合共用时间曲线")
    ap.add_argument("--today", default=timeutil.today_str())
    ap.add_argument("--db", default=ANIME_DB)
    ap.add_argument("--out", default=MODEL_PATH)
    args = ap.parse_args(argv)
    pkg = train_fixed(train_rows(load_train_rows(args.db)), args.today)
    tmp = ensure_parent(args.out) + ".tmp"
    with open(tmp, "wb") as fh:
        pickle.dump(pkg, fh)
    os.replace(tmp, args.out)
    print(f"共用曲线 {pkg['n']} 部 theta={pkg['theta']} 周logL {pkg['loglik']:.4f} -> {args.out}", flush=True)


if __name__ == "__main__":
    main()
