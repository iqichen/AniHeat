"""Kizashi 2.0 混合治愈模型。开播满 730 天是二分类的入组条件及预测期限。

时间验证冻结训练标签和市场快照，测试使用截至 as_of 的观测特征。
本体、制作关系及原作状态来自当前主库，无法还原历史版本。
"""
from __future__ import annotations

import argparse
import json
import pickle
import re
from collections import defaultdict
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
from joblib import Parallel, cpu_count, delayed, parallel_config
from scipy.optimize import minimize
from sklearn.ensemble import ExtraTreesClassifier, HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss, roc_auc_score
from sklearn.model_selection import RepeatedStratifiedKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from backend.db_v2.schema import open_compat_ro
from ..inference import build
from . import legacy_train as legacy
from ..inference.shape import shape_cdf
from .legacy_shape import Q_PRIOR

HERE = Path(__file__).resolve().parent
WIN = build.SEQ_WIN
WINDOW = pd.Timedelta(days=WIN)
THETA0 = np.array([Q_PRIOR[0], 30., np.log(30.), np.log(400.), 0.])
EPS = 1e-12
WEIGHTS = {
    "bin_730d": (0.5, 0.5),
    "cure_hgb_lr": (0.65, 0.35),
    "cure_hgb_et": (0.5, 0.5),
    "cure_pure_hgb": (1.,),
}
CURES = tuple(WEIGHTS)[1:]
INCREASING = {"drive", "mal_score", "log_mal_members", "bili_yr", "pixiv_yr",
              "studio_te", "producer_te_mean", "producer_te_max",
              "log_anilist_pop", "anilist_fav_ratio", "global_heat_mean", "global_heat_min",
              "has_investor", "has_publisher", "has_pub_and_inv"}


def load_data(anime_db, index_db, today):
    with open_compat_ro(anime_db, index_db) as con:
        anime_cols = {r[1] for r in con.execute("PRAGMA main.table_info(anime)")}
        if "in_kizashi" in anime_cols and con.execute(
            "SELECT 1 FROM anime WHERE in_kizashi = 1 LIMIT 1"
        ).fetchone():
            # model_train 本身会过滤没有标签或旧训练记录的番剧。
            label_cols = {r[1] for r in con.execute("PRAGMA main.table_info(sequel_label)")}
            match = " OR ".join(f"l.{key} = a.{key}" for key in ("anime_id", "bgm_id")
                                if key in anime_cols and key in label_cols)
            cohort = f"""
                SELECT a.*, a.episodes AS anime_episodes, l.s2_announce_date
                FROM anime_compat a LEFT JOIN sequel_label l ON {match}
                WHERE a.in_kizashi = 1
            """
        else:
            cohort = """
                SELECT m.*, a.episodes AS anime_episodes
                FROM model_train m JOIN anime a USING(bgm_id)
                WHERE m.status IN ('sequel','announced','unannounced')
            """
        has_aid = "anime_id" in anime_cols
        src_cols = {r[1] for r in con.execute("PRAGMA main.table_info(anime_source)")}
        prod_cols = {r[1] for r in con.execute("PRAGMA main.table_info(anime_producer)")}
        aid_sel = "m.anime_id" if has_aid else "NULL AS anime_id"
        src_join = "s.anime_id=m.anime_id" if (has_aid and "anime_id" in src_cols) else "s.bgm_id=m.bgm_id"
        df = pd.read_sql_query(f"""
            WITH cohort AS ({cohort})
            SELECT {aid_sel}, m.bgm_id, m.mal_id, m.ip_id, m.start_date, m.end_date,
                   m.s2_announce_date, m.anime_drive, m.studio, m.streaming, m.tags,
                   m.source_type, m.anime_episodes AS episodes,
                   w.status AS work_status, w.volumes AS work_volumes,
                   (SELECT count(*) FROM anime prev WHERE prev.ip_id=m.ip_id
                    AND date(prev.start_date)<date(m.start_date)) AS ip_prev_count
            FROM cohort m
            LEFT JOIN anime_source s ON {src_join} AND s.is_primary=1
            LEFT JOIN source_work w ON w.source_id=s.source_id
            WHERE m.end_date IS NOT NULL AND date(m.start_date)<=?
            ORDER BY coalesce(m.anime_id, m.bgm_id)
        """, con, params=(str(today.date()),))
        producers = defaultdict(set)
        prod_cats = defaultdict(list)
        pkey = "anime_id" if (has_aid and "anime_id" in prod_cols) else "bgm_id"
        for pid_key, name, cat in con.execute(f"""
            SELECT ap.{pkey}, p.name, coalesce(p.category, 'other')
            FROM anime_producer ap JOIN producer p USING(producer_id)
            WHERE ap.{pkey} IS NOT NULL
        """):
            if name and name.strip():
                producers[pid_key].add(name.strip())
                prod_cats[pid_key].append(cat)
    df["producers"] = [tuple(sorted(producers[k])) for k in df[pkey]]
    df["prod_cats"] = [tuple(prod_cats[k]) for k in df[pkey]]
    df["studios"] = [tuple(sorted({s.strip() for s in v.split("、") if s.strip()}))
                     for v in df.studio.fillna("")]
    for src, dest in [("start_date", "sd"), ("end_date", "ed"), ("s2_announce_date", "ad")]:
        df[dest] = pd.to_datetime(df[src].astype("string").str[:10], errors="coerce")
    df = df.loc[df.ed.notna() & (df.sd <= today)].reset_index(drop=True)
    df["L"] = (df.ed - df.sd).dt.days.clip(lower=0)
    return df


def raw_features(df, anime_db, index_db, cutoff):
    # 纯番剧本体 + 制作委员会结构 + 原作基本面 + 跨市场基本面（零 Bangumi 特定特征）
    seq = legacy.train_seq
    sm, tg = df.streaming.map(seq._lst), df.tags.map(seq._lst)
    src_text = df.source_type.fillna("").astype(str)
    cats = df.prod_cats
    inv_cnt = cats.map(lambda c: sum(1 for v in c if v == "investor"))
    pub_cnt = cats.map(lambda c: sum(1 for v in c if v == "publisher"))
    brd_cnt = cats.map(lambda c: sum(1 for v in c if v == "broadcaster"))
    x = pd.DataFrame({
        "drive": df.anime_drive.map({**seq.DRIVE, "SS": 4}).fillna(0),
        "episodes": df.episodes,
        "is_cour2": (df.episodes.fillna(0) >= 20).astype(float),
        "ip_prev_count": df.ip_prev_count,
        "is_original": src_text.str.contains("原创|Original", case=False).astype(float),
        "is_manga": src_text.str.contains("漫画|Manga", case=False).astype(float),
        "is_novel": src_text.str.contains("小说|Novel", case=False).astype(float),
        "source_releasing": df.work_status.eq("RELEASING").astype(float),
        "source_finished": df.work_status.eq("FINISHED").astype(float),
        "log_source_volumes": np.log1p(df.work_volumes.fillna(0).clip(lower=0)),
        "producer_count": df.producers.map(len),
        "has_investor": (inv_cnt > 0).astype(float),
        "has_publisher": (pub_cnt > 0).astype(float),
        "has_broadcaster": (brd_cnt > 0).astype(float),
        "has_pub_and_inv": ((inv_cnt > 0) & (pub_cnt > 0)).astype(float),
        "sm_prime": sm.map(lambda row: int("Amazon Prime Video" in row)),
        "sm_cnt": sm.map(len), "tg_cnt": tg.map(len),
    })
    for prefix, items, groups in [("sm_", sm, seq.SM_GROUPS), ("tg_", tg, seq.TAG_GROUPS)]:
        for name, group in groups.items():
            x[prefix + name] = [len(set(row) & group) for row in items]
    until = str((cutoff + pd.Timedelta(days=1)).date())
    with open_compat_ro(anime_db, index_db) as con:
        for key, table, fields in [
            ("bgm_id", "anime_metric_snapshot", {
                "mal_score": "mal_score",
                "mal_members": "log_mal_members",
                "anilist_popularity": "log_anilist_pop",
                "anilist_favourites": "_al_fav",
            }),
            ("ip_id", "ip_metric_snapshot", {"bili_heat": "bili_yr", "pixiv_illusts": "pixiv_yr"}),
        ]:
            for field, col in fields.items():
                values = dict(con.execute(f"""
                    SELECT {key}, {field} FROM (
                        SELECT {key}, {field}, row_number() OVER (
                            PARTITION BY {key} ORDER BY captured_at DESC, source
                        ) AS rn FROM hist.{table} WHERE (substr(captured_at, 1, 10) <= ? OR quality='legacy') AND {field} IS NOT NULL
                    ) WHERE rn=1
                """, (until,)))
                x[col] = df[key].map(values).astype(float)
    x["anilist_fav_ratio"] = x["_al_fav"] / x["log_anilist_pop"].clip(lower=1.0)
    x = x.drop(columns=["_al_fav"])
    x["log_mal_members"] = np.log1p(x.log_mal_members.clip(lower=0))
    x["log_anilist_pop"] = np.log1p(x.log_anilist_pop.clip(lower=0))
    # 跨市场共振：同开播年内对中/日/海外三地体量做粗归一化（折内还会做精确分位）
    yr = df.sd.dt.year
    b_r = x["bili_yr"].groupby(yr).rank(pct=True)
    p_r = x["pixiv_yr"].groupby(yr).rank(pct=True)
    m_r = x["log_mal_members"].groupby(yr).rank(pct=True)
    x["global_heat_mean"] = pd.concat([b_r, p_r, m_r], axis=1).mean(axis=1)
    x["global_heat_min"] = pd.concat([b_r, p_r, m_r], axis=1).min(axis=1)
    return x.astype(float).replace([np.inf, -np.inf], np.nan)


def observations(df, cutoff):
    event = df.ad <= cutoff
    t = (df.ad.where(event, cutoff) - df.sd).dt.days
    return event.to_numpy(bool), t.to_numpy(float), df.L.to_numpy(float)


def remain_share(theta, L, t):
    """build.remain_share 的逐行连续时间版，允许 t 为多组周区间端点。"""
    L, t = np.asarray(L, float), np.asarray(t, float)
    end = L + WIN
    fl, fe = shape_cdf(theta, L, np.stack([L, end]))
    ft = shape_cdf(theta, L, t)
    ratio = np.clip((fe - ft) / np.maximum(fe - fl, 1e-9), 0., 1.)
    middle = build.LATE_SHARE + (1 - build.LATE_SHARE) * ratio
    tail = build.LATE_SHARE * np.exp(-np.maximum(t - end, 0.) / build.LATE_MEAN_DAYS)
    return np.where(t <= L, 1., np.where(t > end, tail, middle))


def fit_shape(theta, u, event, t, L):
    # 周窗完全位于完结前时模型质量为零。只对质量设下限，保留 log(u)。
    # 向量化计算归一化边界和两个周窗端点的 CDF。
    # 完全落在指数尾部的周窗直接在对数域计算，避免两次极小概率相减。
    tail = event & (t - 3.5 >= L + WIN)
    tail_log_mass = (np.log(build.LATE_SHARE)
                     - (t[tail] - 3.5 - L[tail] - WIN) / build.LATE_MEAN_DAYS
                     + np.log(-np.expm1(-7 / build.LATE_MEAN_DAYS)))
    fixed = np.log(u[event]).sum() + tail_log_mass.sum()
    active = ~tail
    t, L, event, u = t[active], L[active], event[active], u[active]
    n = len(t) + len(tail_log_mass)
    times = np.stack([np.where(event, t - 3.5, t), np.where(event, t + 3.5, t)])

    def loss(th):
        left, right = remain_share(th, L, times)
        hits = np.log(np.maximum((left - right)[event], EPS))
        cens = np.log1p(-u[~event] * (1 - left[~event]))
        prior = 0.5 * ((th[0] - Q_PRIOR[0]) / Q_PRIOR[1]) ** 2
        return prior - fixed - hits.sum() - cens.sum()

    # 对 delta/sigma 加界，避免截断正态的归一化因子在 L=0 时舍入到零。
    bounds = [(-6., 6.), (-6., 365.), (0., 6.), (0., 10.), (-3., 1.5)]
    res = minimize(loss, theta, method="L-BFGS-B", bounds=bounds,
                   options={"maxiter": 150, "ftol": 1e-9})
    if not res.success or not np.isfinite(res.fun):
        res = minimize(loss, theta, method="Powell", bounds=bounds, options={"maxiter": 150})
    if not res.success or not np.isfinite(res.fun):
        raise RuntimeError(f"时间曲线优化失败 {res.message}")
    best = res.x if res.fun <= loss(theta) else theta
    return best, float(-loss(best) / n)


def fit_models(name, x, w):
    # 每行总权重为 1。纯正、纯负样本不生成零权重副本。
    pos, neg = np.flatnonzero(w > 0), np.flatnonzero(w < 1)
    rows = np.r_[pos, neg]
    labels = np.r_[np.ones(len(pos), int), np.zeros(len(neg), int)]
    weights = np.r_[w[pos], 1 - w[neg]]
    if not len(pos) or not len(neg):
        raise ValueError(f"{name} 训练折缺少一个类别")
    design = x.iloc[rows]
    hgb = HistGradientBoostingClassifier(
        max_depth=3, learning_rate=0.05, l2_regularization=1.5,
        monotonic_cst=[int(c in INCREASING) for c in x], early_stopping=False, random_state=0)
    models = [hgb.fit(design, labels, sample_weight=weights)]
    if name == "cure_hgb_lr":
        lr = make_pipeline(StandardScaler(), LogisticRegression(C=0.5, max_iter=1000))
        lr.fit(design, labels, standardscaler__sample_weight=weights,
               logisticregression__sample_weight=weights)
        models.append(lr)
    elif name in ("bin_730d", "cure_hgb_et"):
        et = ExtraTreesClassifier(n_estimators=400, min_samples_leaf=5, criterion="log_loss",
                                  random_state=0, n_jobs=1)
        models.append(et.fit(design, labels, sample_weight=weights))
    return models


def predict(name, models, x):
    p = sum(a * m.predict_proba(x)[:, 1] for a, m in zip(WEIGHTS[name], models))
    return np.clip(p, EPS, 1 - EPS)


def fit_em(name, x, event, t, L):
    theta = THETA0.copy()
    w = np.where(event, 1., np.where(t > WIN, 0.05, 0.3 * remain_share(theta, L, t)))
    history = []
    for step in range(10):
        models = fit_models(name, x, w)
        u = predict(name, models, x)
        theta, ll = fit_shape(theta, u, event, t, L)
        us = u * remain_share(theta, L, t)
        updated = np.where(event, 1., us / (1 - u + us))
        delta = float(np.mean(np.abs(updated[~event] - w[~event])))
        if not np.isfinite([ll, delta, *theta]).all():
            raise ValueError(f"{name} EM 出现非有限值")
        history.append(dict(loglik=ll, delta=delta, theta=theta.tolist()))
        w = updated
        if step >= 5 and delta < 1e-4:
            break
    return models, theta, u, history


def design(df, raw, tr, te, target):
    # 固定内层五折，编码使用截止日已知的事件，避免跨轮后验把本行标签带回编码。
    # 外折之外的标签一律不传给编码器。分位数、缺失填充也仅用 tr。
    y = np.zeros(len(df), dtype=int)
    y[tr] = target
    return legacy.fold_features(df, raw, y, tr, te)


def run_fold(df, raw, mature, young, te, cutoff, horizon, names=tuple(WEIGHTS)):
    tr = np.concatenate([mature, young])
    if np.intersect1d(tr, te).size or (df.sd.iloc[tr] > cutoff).any():
        raise ValueError("训练折包含测试行或未来样本")
    event, t, L = observations(df.iloc[tr], cutoff)
    n = len(mature)
    scores, latent, traces = {}, {}, {}
    with threadpool_limits(limits=1):
        if "bin_730d" in names:
            y = event[:n] & (t[:n] <= WIN)
            xb, _ = design(df, raw, mature, te, y)
            models = fit_models("bin_730d", xb.iloc[mature], y.astype(float))
            scores["bin_730d"] = predict("bin_730d", models, xb.iloc[te])
        x, _ = design(df, raw, tr, te, event)
        length = df.L.iloc[te].to_numpy(float)
        for name in names:
            if name in CURES:
                models, theta, _, traces[name] = fit_em(name, x.iloc[tr], event, t, L)
                latent[name] = predict(name, models, x.iloc[te])
                scores[name] = latent[name] * (1 - remain_share(theta, length, horizon))
    info = dict(cutoff=str(cutoff.date()), n_bin=n, n_cure=len(tr), n_test=len(te),
                events=int(event.sum()), early_windows=int(np.sum(event & (t + 3.5 <= L))),
                late_events=int(np.sum(event & (t > L + WIN))), em=traces)
    return te, scores, latent, info


def metrics(y, p):
    if not np.isfinite(p).all():
        raise ValueError("预测含非有限概率")
    bins = np.minimum((p * 10).astype(int), 9)
    return dict(auc_all=float(roc_auc_score(y, p)) if len(np.unique(y)) == 2 else None,
                brier=float(np.mean((y - p) ** 2)),
                logloss=float(log_loss(y, np.clip(p, EPS, 1 - EPS), labels=[0, 1])),
                ece10=float(np.abs(np.bincount(bins, weights=p - y)).sum() / len(y)))


def summarize(label, df, te, y, scores, folds):
    rows = {name: metrics(y, p) for name, p in scores.items()}
    print(f"\n{label}   test={len(y)}  positives={int(y.sum())}  "
          f"train(bin/cure)={folds[0]['n_bin']}/{folds[0]['n_cure']} (first fold)")
    print(f"{'model':<17} {'auc_all':>10} {'brier':>10} {'logloss':>10} {'ece10':>10}")
    for name, row in rows.items():
        print(f"{name:<17} " + " ".join(f"{v:10.5f}" if v is not None else "       n/a"
                                         for v in row.values()), flush=True)
    return dict(n_test=len(te), pos=int(y.sum()), results=rows, folds=folds,
                bgm_id=df.bgm_id.iloc[te].tolist(), target=y.astype(int).tolist(),
                predictions={name: p.tolist() for name, p in scores.items()})


def evaluate(df, raw, today, args):
    event, t, _ = observations(df, today)
    y = (event & (t <= WIN)).astype(int)
    mask = (df.sd <= today - WINDOW).to_numpy()
    idx, young = np.flatnonzero(mask), np.flatnonzero(~mask)
    if np.bincount(y[idx], minlength=2).min() < 5:
        raise ValueError("5×3 OOF 要求成熟样本正负类各至少 5 部")
    cv = RepeatedStratifiedKFold(n_splits=5, n_repeats=3, random_state=0)
    print(f"as_of={today.date()}  total={len(df)}  mature={len(idx)}  young={len(young)}",
          flush=True)
    with parallel_config(backend="loky", n_jobs=args.jobs, inner_max_num_threads=1):
        runs = Parallel()(delayed(run_fold)(df, raw, idx[a], young, idx[b], today, WIN)
                          for a, b in cv.split(idx, y[idx]))
    scores = {name: np.zeros(len(df)) for name in WEIGHTS}
    latent = {name: np.zeros(len(df)) for name in CURES}
    counts = np.zeros(len(df), int)
    folds = []
    for te, ps, us, info in runs:
        counts[te] += 1
        for name, p in ps.items():
            scores[name][te] += p / 3
        for name, u in us.items():
            latent[name][te] += u / 3
        folds.append(info)
    if not np.array_equal(counts, 3 * mask):
        raise RuntimeError("OOF 覆盖异常")
    report = dict(as_of=str(today.date()), anime_db=args.anime_db, index_db=args.index_db,
                  n=len(df), mature=len(idx), immature=len(young), seed=0, alpha=legacy.ALPHA,
                  features=list(raw) + ["studio_te", *legacy.PROD[1:]], weights=WEIGHTS,
                  window=WIN, late_share=build.LATE_SHARE, late_mean_days=build.LATE_MEAN_DAYS,
                  protocol="OOF and time: event by start+730. Recent: event by as_of. "
                           "bin_730d always outputs its fixed 730-day score; cure outputs u*G(horizon). "
                           "Train metrics frozen at cutoff, test metrics at as_of. "
                           "Current catalog, relationships, source status and eligibility.")
    report["oof"] = summarize("5x3 OOF / 730d", df, idx, y[idx],
                              {k: v[idx] for k, v in scores.items()}, folds)
    for key, start in [("time", "2023-01-01"), ("recent", "2025-01-01")]:
        cutoff = pd.Timestamp(start)
        test = (df.sd >= cutoff).to_numpy()
        te = np.flatnonzero(test & mask if key == "time" else test)
        if not len(te):
            report[key] = dict(n_test=0, results={}, start=start)
            print(f"{key} {start} 无可用测试样本")
            continue
        # 额外限制至两年前同日，避免闰年让基线多纳入一天。
        limit = min(cutoff - WINDOW, cutoff - pd.DateOffset(years=2))
        old = (df.sd <= limit).to_numpy()
        tr, extra = np.flatnonzero(old), np.flatnonzero(~test & ~old)
        historical = raw_features(df, args.anime_db, args.index_db, cutoff)
        historical.iloc[te] = raw.iloc[te]
        horizon = WIN if key == "time" else (today - df.sd.iloc[te]).dt.days.to_numpy(float)
        target = y[te] if key == "time" else event[te].astype(int)
        _, ps, _, info = run_fold(df, historical, tr, extra, te, cutoff, horizon)
        market = ["bili_yr", "pixiv_yr", "mal_score", "log_mal_members"]
        coverage = historical.loc[~test, market].count().to_dict()
        print(f"{key} train snapshot counts {coverage}")
        report[key] = summarize(f"{key} >= {start}", df, te, target, ps, [info])
        report[key].update(start=start, bin_last_start=str(limit.date()), market_counts=coverage)
        if key == "recent":
            # 原始二分类分数始终对应 730 天。额外报告按训练折内 730 天正例的
            # 经验官宣日期分布折算后的即时分数，单列以免改变原基线定义。
            observed, days, _ = observations(df.iloc[tr], cutoff)
            hits = np.sort(days[observed & (days <= WIN)])
            fraction = hits.searchsorted(horizon, side="right") / len(hits)
            adjusted = ps["bin_730d"] * fraction
            adjusted_stats = metrics(target, adjusted)
            report[key]["bin_elapsed"] = dict(metrics=adjusted_stats, predictions=adjusted.tolist(),
                                              method="bin_730d * empirical CDF of train positives")
            print("bin_730d adjusted for elapsed days", adjusted_stats)

    def auc(key, name):
        value = report[key]["results"].get(name, {}).get("auc_all")
        return -1. if value is None else value

    report["selection"] = "cure only: max(time auc, oof auc, -oof brier); recent held out"
    report["winner"] = max(CURES, key=lambda k: (
        auc("time", k), auc("oof", k), -report["oof"]["results"][k]["brier"]))
    return report, latent


def promote(df, raw, today, args, report, latent):
    name = report["winner"] if args.promote == "auto" else args.promote
    mature = (df.sd <= today - WINDOW).to_numpy()
    old, young = np.flatnonzero(mature), np.flatnonzero(~mature)
    p = latent[name].copy()
    # 原 OOF 每一折都用到全部新番。单独交叉拟合新番，保证 p2 不含本行事件。
    if len(young):
        parts = np.array_split(np.random.default_rng(0).permutation(young), min(5, len(young)))
        with parallel_config(backend="loky", n_jobs=args.jobs, inner_max_num_threads=1):
            runs = Parallel()(delayed(run_fold)(
                df, raw, old, np.setdiff1d(young, te), te, today, WIN, (name,)) for te in parts)
        for te, _, us, _ in runs:
            p[te] = us[name]
    if not np.all(np.isfinite(p) & (p > 0) & (p < 1)):
        raise ValueError("最终概率表异常")
    event, t, L = observations(df, today)
    with threadpool_limits(limits=1):
        x, state = design(df, raw, np.arange(len(df)), np.array([], int), event)
        models, theta, u, history = fit_em(name, x, event, t, L)
    p2 = {}
    for i in np.r_[old, young]:
        mal = df.mal_id.iat[i]
        if pd.notna(mal):
            p2.setdefault(int(mal), float(p[i]))
    if not p2:
        raise ValueError("没有可写入概率表的 MAL ID")
    trained = str(today.date())
    shape = dict(kind="fixed", theta=theta.tolist(), u0=float(np.median(u)), trained_at=trained,
                 n=len(df), loglik=history[-1]["loglik"])
    stats = dict(report["oof"]["results"][name])
    stats.update(n_train=len(df), pos=int(event.sum()), n_feat=len(x.columns),
                 brier_all=stats["brier"], n_oof=len(old), n_p2=len(p2))
    version = f"2.0kizashi_{name}_f{len(x.columns)}_{stats['auc_all']*1000:03.0f}_{trained}"
    cols = list(x)
    pkg = dict(kind="seq", name=version, win=WIN, cut=trained, trained_at=trained,
               p2=p2, src=dict.fromkeys(p2, "oof"), cols=cols, metrics=stats, experiment=name)
    bundle = dict(models=models, avg="weighted", weights=list(WEIGHTS[name]), cols=cols,
                  cut=trained, preprocessing=state, experiment=name, shape=shape)
    line = f'MODEL_NAME = "{version}"'
    directory = HERE.parent / "weights"
    files = {directory / filename: pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
             for filename, obj in [(version + "_models.pkl", bundle), (version + ".pkl", pkg),
                                   ("shape.pkl", shape)]}
    if args.write_version:
        path = HERE.parent / "version.py"
        content, n = re.subn(r'(?m)^MODEL_NAME = "[^"\r\n]+"', line, path.read_bytes().decode("utf-8"))
        if n != 1:
            raise ValueError("无法唯一定位 MODEL_NAME")
        files[path] = content.encode("utf-8")
    for path, payload in files.items():
        legacy.atomic_write(path, payload)
    print(f"{directory}\n{line}")
    return dict(name=version, experiment=name, metrics=stats, shape=shape, em=history,
                write_version=args.write_version)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--anime-db", default="data/anime.db")
    parser.add_argument("--index-db", default="data/heat_index.db")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    parser.add_argument("--jobs", type=int, default=min(cpu_count(), 6))
    parser.add_argument("--promote", nargs="?", const="auto", choices=("auto", *CURES))
    parser.add_argument("--write-version", action="store_true")
    args = parser.parse_args(argv)
    if args.write_version and not args.promote:
        parser.error("--write-version 需要 --promote")
    if not args.jobs:
        parser.error("--jobs 不能为 0")
    today = pd.Timestamp(args.as_of)
    df = load_data(args.anime_db, args.index_db, today)
    raw = raw_features(df, args.anime_db, args.index_db, today)
    report, latent = evaluate(df, raw, today, args)
    path = HERE.parents[1] / "cache" / "reports" / f"kizashi_cure_{args.as_of}.json"

    def save():
        legacy.atomic_write(path, json.dumps(report, ensure_ascii=False, indent=2,
                                             allow_nan=False).encode("utf-8"))

    save()
    print(f"winner={report['winner']}  {path}", flush=True)
    if args.promote:
        report["promotion"] = promote(df, raw, today, args, report, latent)
        save()


if __name__ == "__main__":
    main()
