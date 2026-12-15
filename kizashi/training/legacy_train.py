"""Kizashi 2.0 离线消融与晋升。时间验证按开播日期划分，非历史时点回放。"""
from __future__ import annotations

import argparse
import json
import os
import pickle
import re
from collections import defaultdict
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import pandas as pd
from joblib import Parallel, delayed, cpu_count, parallel_config
from sklearn.metrics import log_loss, roc_auc_score
from sklearn.model_selection import RepeatedStratifiedKFold, StratifiedGroupKFold, StratifiedKFold
from threadpoolctl import threadpool_limits

from backend.db_v2.schema import open_compat_ro
from ..inference import build
from . import legacy_seq as train_seq, legacy_shape as train_shape
from .legacy_seq import WIN

HERE = Path(__file__).resolve().parent
TIME = "2023-01-01"
ALPHA = 20
PROD = ["producer_count", "producer_te_mean", "producer_te_max"]
BGM = ["bgm_finish_ratio", "bgm_drop_ratio", "bgm_wish_ratio", "bgm_doing_ratio", "log_bgm_total"]
ANI = ["source_releasing", "source_finished", "log_anilist_popularity", "anilist_fav_ratio"]


def load_data(anime_db, index_db, today):
    until = str((today + pd.Timedelta(days=1)).date())
    with open_compat_ro(anime_db, index_db) as con:
        df = pd.read_sql_query("""
            WITH ranked AS (
                SELECT *, row_number() OVER (
                    PARTITION BY bgm_id, source ORDER BY captured_at DESC
                ) AS rn
                FROM hist.anime_metric_snapshot
                WHERE source IN ('bangumi','anilist') AND captured_at < ?
            )
            SELECT m.*, w.status AS work_status, b.bgm_wish, b.bgm_doing,
                   b.bgm_collect, b.bgm_on_hold, b.bgm_dropped,
                   a.anilist_popularity, a.anilist_favourites
            FROM model_train m
            LEFT JOIN anime_source s ON s.bgm_id=m.bgm_id AND s.is_primary=1
            LEFT JOIN source_work w ON w.source_id=s.source_id
            LEFT JOIN ranked b ON b.bgm_id=m.bgm_id AND b.source='bangumi' AND b.rn=1
            LEFT JOIN ranked a ON a.bgm_id=m.bgm_id AND a.source='anilist' AND a.rn=1
            ORDER BY m.bgm_id
        """, con, params=(until,))
        # 兼容视图的 latest 没有日期上限。只替换受未来快照影响的值。
        for key, table, fields in [
            ("bgm_id", "anime_metric_snapshot", ("mal_score", "mal_members")),
            ("ip_id", "ip_metric_snapshot", ("bili_heat", "pixiv_illusts")),
        ]:
            for field in fields:
                history = dict(con.execute(f"""
                    SELECT x.{key}, (SELECT h.{field} FROM hist.{table} h
                        WHERE h.{key}=x.{key} AND h.captured_at < ? AND h.{field} IS NOT NULL
                        ORDER BY h.captured_at DESC, h.source LIMIT 1)
                    FROM hist.{table} x WHERE x.captured_at >= ? AND x.{field} IS NOT NULL
                    GROUP BY x.{key}
                """, (until, until)))
                if history:
                    df[field] = df[field].mask(df[key].isin(history), df[key].map(history))
        producers = defaultdict(set)
        for bid, name in con.execute("""
            SELECT ap.bgm_id, p.name FROM anime_producer ap JOIN producer p USING(producer_id)
        """):
            if name and name.strip():
                producers[bid].add(name.strip())
    df["producers"] = [tuple(sorted(producers[k])) for k in df.bgm_id]
    df["studios"] = [tuple(sorted({s.strip() for s in str(v).split("、") if s.strip()}))
                     for v in df.studio.fillna("")]
    for col in ("start_date", "end_date", "s2_announce_date"):
        df[col] = pd.to_datetime(df[col].astype("string").str[:10], errors="coerce")
    df["sd"] = df.start_date
    df["ad"] = df.s2_announce_date.where(df.s2_announce_date <= today)
    return df


def raw_features(df):
    # 复用 B1 的平台和标签定义。年内排名和中位数延迟到每个训练折。
    sm, tg = df.streaming.map(train_seq._lst), df.tags.map(train_seq._lst)
    x = pd.DataFrame({
        "drive": df.anime_drive.map({**train_seq.DRIVE, "SS": 4}).fillna(0),
        "mal_score": df.mal_score,
        "sm_prime": sm.map(lambda items: int("Amazon Prime Video" in items)),
        "sm_cnt": sm.map(len),
    })
    for prefix, items, groups in [("sm_", sm, train_seq.SM_GROUPS), ("tg_", tg, train_seq.TAG_GROUPS)]:
        for name, group in groups.items():
            x[prefix + name] = [len(set(row) & group) for row in items]
    x["tg_cnt"] = tg.map(len)
    x["bili_yr"] = df.bili_heat.fillna(0)
    x["pixiv_yr"] = df.pixiv_illusts.fillna(0)
    base = list(x)
    x["log_mal_members"] = np.log1p(df.mal_members.astype(float).clip(lower=0))
    x["producer_count"] = df.producers.map(len)
    counts = df[["bgm_collect", "bgm_dropped", "bgm_wish", "bgm_doing", "bgm_on_hold"]].astype(float)
    total = counts.sum(axis=1, min_count=5)
    for name, field in zip(BGM, counts.columns[:4]):
        x[name] = counts[field] / total.clip(lower=1)
    x["log_bgm_total"] = np.log1p(total)
    x["source_releasing"] = df.work_status.eq("RELEASING")
    x["source_finished"] = df.work_status.eq("FINISHED")
    pop = df.anilist_popularity.astype(float)
    x["log_anilist_popularity"] = np.log1p(pop)
    x["anilist_fav_ratio"] = df.anilist_favourites.astype(float) / pop.clip(lower=1)
    s1 = base + ["log_mal_members", "studio_te"]
    return x.astype(float), {
        "S0": base, "S1": s1, "S2": s1 + PROD, "S3": s1 + BGM, "S4": s1 + ANI,
        "S5_all": s1 + PROD + BGM + ANI,
        "S5_best": s1 + PROD + ANI,  # 预先固定组合，避免按验证集挑选特征组
    }


def target_map(names, y, indices):
    prior = float(y[indices].mean())
    stats = defaultdict(lambda: [0, 0])
    for i in indices:
        for name in names[i]:
            stats[name][0] += y[i]
            stats[name][1] += 1
    return prior, {k: (hits + ALPHA * prior) / (n + ALPHA) for k, (hits, n) in stats.items()}


def encode(names, indices, mapping):
    prior, lookup = mapping
    for i in indices:
        values = [lookup.get(k, prior) for k in names[i]] or [prior]
        yield sum(values) / len(values), max(values)


def fold_features(df, raw, y, tr, te, grouped=False):
    med = raw.iloc[tr].median().fillna(0)
    x = raw.fillna(med)
    state = {"medians": med.to_dict(), "alpha": ALPHA, "ranks": {}}
    years = df.sd.dt.year.fillna(-1).to_numpy()
    for col in ("bili_yr", "pixiv_yr"):
        vals = x[col].to_numpy()
        refs = {year: np.sort(vals[tr[years[tr] == year]]) for year in np.unique(years[tr])}
        refs[None] = np.sort(vals[tr])
        state["ranks"][col] = refs
        ranks = np.empty(len(x))
        for year in np.unique(years):
            mask = years == year
            ref = refs.get(year, refs[None])
            left = ref.searchsorted(vals[mask])
            right = ref.searchsorted(vals[mask], side="right")
            # 与 pandas rank(pct=True) 的并列平均名次一致。未见年份用全训练折。
            ranks[mask] = (left + right + (right > left)) / (2 * len(ref))
        x[col] = ranks

    if grouped:
        inner = StratifiedGroupKFold(5, shuffle=True, random_state=17).split(tr, y[tr], df.ip_id.iloc[tr])
    else:
        inner = StratifiedKFold(5, shuffle=True, random_state=17).split(tr, y[tr])
    splits = [(tr[a], tr[b]) for a, b in inner]
    for field, cols in [("studios", ["studio_te"]), ("producers", PROD[1:])]:
        names = df[field].to_numpy()
        out = np.zeros((len(df), 2))
        for fit, valid in splits:
            out[valid] = list(encode(names, valid, target_map(names, y, fit)))
        state[field] = target_map(names, y, tr)
        if len(te):
            out[te] = list(encode(names, te, state[field]))
        x[cols] = out[:, :len(cols)]
    return x, state


def weights(name):
    return train_seq.W if name == "S0" else (0.5, 0.5)


def fit_predict(x, y, tr, te, name, cols):
    model = train_seq.make_model(cols)
    model.ms[1].set_params(n_jobs=1)  # 并行单位为折
    model.fit(x.iloc[tr][cols], y[tr])
    p = np.zeros(len(te))
    if len(te):
        for w, estimator in zip(weights(name), model.ms):
            p += w * estimator.predict_proba(x.iloc[te][cols])[:, 1]
    return p, model.ms


def predict_fold(df, raw, y, configs, kind, tr, te):
    with threadpool_limits(limits=1):
        x, _ = fold_features(df, raw, y, tr, te, kind == "group")
        return kind, te, {k: fit_predict(x, y, tr, te, k, cols)[0] for k, cols in configs.items()}


def predictions(df, raw, y, configs, jobs, repeats, validation):
    idx = np.flatnonzero(df.mature)
    cv = RepeatedStratifiedKFold(n_splits=5, n_repeats=repeats, random_state=0)
    splits = [("all", idx[a], idx[b]) for a, b in cv.split(idx, y[idx])]
    if validation:
        group = StratifiedGroupKFold(5, shuffle=True, random_state=0)
        splits.extend(("group", idx[a], idx[b]) for a, b in group.split(idx, y[idx], df.ip_id.iloc[idx]))
        early = (df.sd.iloc[idx] < TIME).to_numpy()
        splits.append(("time", idx[early], idx[~early]))
    with parallel_config(backend="loky", n_jobs=jobs, inner_max_num_threads=1):
        results = Parallel()(delayed(predict_fold)(df, raw, y, configs, *s) for s in splits)
    scores = {k: {kind: np.zeros(len(df)) for kind in ("all", "group", "time")} for k in configs}
    for kind, te, preds in results:
        for k, p in preds.items():
            scores[k][kind][te] += p / (repeats if kind == "all" else 1)
    return scores


def metrics(y, p):
    bins = np.minimum((p * 10).astype(int), 9)
    return {
        "auc": float(roc_auc_score(y, p)),
        "brier": float(np.mean((y - p) ** 2)),
        "logloss": float(log_loss(y, p, labels=[0, 1])),
        "ece10": float(np.abs(np.bincount(bins, weights=p - y)).sum() / len(y)),
    }


def evaluate(df, raw, y, configs, jobs):
    m = df.mature.to_numpy()
    t = m & (df.sd >= TIME).to_numpy()
    for label, mask in [("全部", m), ("时间训练", m & ~t), ("时间验证", t)]:
        if len(np.unique(y[mask])) != 2:
            raise ValueError(f"{label}集需要正负两类样本")
    scores = predictions(df, raw, y, configs, jobs, 3, True)
    rows = {}
    for name, ps in scores.items():
        row = metrics(y[m], ps["all"][m])
        row["auc_all"] = row.pop("auc")
        for kind, mask in [("group", m), ("time", t)]:
            row.update({f"{kind}_{k}": v for k, v in metrics(y[mask], ps[kind][mask]).items()})
        rows[name] = dict(row, cols=configs[name], n_feat=len(configs[name]), weights=weights(name))
    fields = ["auc_all", "brier", "logloss", "ece10", "group_auc", "time_auc", "time_brier",
              "Δtime_auc", "Δauc"]
    print("exp       n " + " ".join(f"{f:>10}" for f in fields))
    for name, row in rows.items():
        row["Δtime_auc"] = row["time_auc"] - rows["S1"]["time_auc"]
        row["Δauc"] = row["auc_all"] - rows["S1"]["auc_all"]
        print(f"{name:<8} {row['n_feat']:2d} " + " ".join(f"{row[f]:10.5f}" for f in fields))
    winner = max(rows, key=lambda k: (rows[k]["time_auc"], rows[k]["auc_all"], -rows[k]["brier"]))
    return {"n_train": int(m.sum()), "pos": int(y[m].sum()), "time_test_n": int(t.sum()),
            "time_test_pos": int(y[t].sum()), "split": TIME, "seed": 0, "alpha": ALPHA,
            "protocol": "5x3 stratified OOF, 5-fold IP OOF, start-date split (as-of features)",
            "delta_reference": "S1", "S5_best": "S1 + producers + AniList",
            "selection": "max(time_auc, auc_all, -brier)", "winner": winner, "results": rows}


def refit_shape(df, p2, today):
    # train_fixed 默认读当前线上模型。此处直接注入本轮概率。
    valid = df.mal_id.notna() & df.sd.notna() & df.end_date.notna() & (df.sd <= today)
    rows = train_shape.train_rows(df.loc[valid].to_dict("records"))
    fr = train_shape.cut(build.frame(rows, today))
    prob = np.clip(np.array([p2[int(m)] for m in fr.mal_id]), 1e-3, 0.999)
    theta, ll = train_shape.fit_fixed(fr, prob)
    shape = {"kind": "fixed", "theta": theta.tolist(), "u0": float(np.median(prob)),
             "trained_at": train_shape.timeutil.iso(), "n": len(fr), "loglik": float(ll)}
    return shape, fr


def date_error(theta, fr):
    """同 train_shape 拟合范围内的已宣布样本。完结后 30 天仍未宣布则更新中位日。"""
    events = fr.loc[fr.event]
    length = events.L.to_numpy(float)
    actual = events["T"].to_numpy(float)
    check = length + 30
    seen = train_shape.shape_cdf(theta, length, check)
    target = np.where(actual > check, (1 + seen) / 2, 0.5)
    lo = np.zeros_like(length)
    hi = length + build.MIN_HORIZON
    for _ in range(32):
        mid = (lo + hi) / 2
        below = train_shape.shape_cdf(theta, length, mid) < target
        lo, hi = np.where(below, mid, lo), np.where(below, hi, mid)
    return float(np.median(np.abs(actual - (lo + hi) / 2)))


def atomic_write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    f = NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(f.name)
    try:
        with f:
            f.write(payload)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def promote(df, raw, y, exp, cols, args):
    today = pd.Timestamp(args.as_of)
    m = df.mature.to_numpy()
    tr, te = np.flatnonzero(m), np.flatnonzero(~m)
    p = predictions(df, raw, y, {exp: cols}, args.jobs, 5, False)[exp]["all"]
    with threadpool_limits(limits=1):
        x, state = fold_features(df, raw, y, tr, te)
        fit, models = fit_predict(x, y, tr, te, exp, cols)
    p[te] = fit
    p2, src = {}, {}
    # 若 MAL 编号重复，优先保留成熟样本的折外预测。
    for i in np.concatenate([tr, te]):
        mal = df.mal_id.iat[i]
        if pd.notna(mal) and int(mal) not in p2:
            p2[int(mal)] = float(p[i])
            src[int(mal)] = "oof" if m[i] else "fit"

    shape, fr = refit_shape(df, p2, today)
    theta = np.asarray(shape["theta"])
    length = (df.end_date - df.sd).dt.days.clip(lower=0)
    horizon = df.sd + pd.to_timedelta(length + WIN, unit="D")
    ok = m & df.mal_id.notna().to_numpy() & (horizon <= today).to_numpy()
    y2 = (df.ad <= horizon).to_numpy()[ok]
    if len(np.unique(y2)) != 2:
        raise ValueError("两年 AUC 需要正负两类已满完结后 730 天的样本")
    L = length.to_numpy(float)[ok]
    p2y = p[ok] * train_shape.shape_cdf(theta, L, L + WIN - 0.5)
    auc2 = float(roc_auc_score(y2, p2y))
    err = date_error(theta, fr)
    stats = metrics(y[m], p[m])
    auc = stats.pop("auc")
    if not np.isfinite([auc, auc2, err, shape["loglik"], *theta]).all():
        raise ValueError("晋升指标或曲线参数非有限值，未写入模型")
    calib = pd.DataFrame({"d": df.anime_drive[m].values, "p": p[m], "y": y[m]}).groupby("d").mean()
    stats.update(n_train=len(tr), pos=int(y[m].sum()), n_feat=len(cols), auc_all=auc,
                 brier_all=stats["brier"], tp2y_n=len(y2), tp2y_pos=int(y2.sum()), auc_tp2y=auc2,
                 date_err_days=err, drive_calib=calib.to_dict("index"))
    name = f"2.0kizashi_f{len(cols)}_{auc*1000:03.0f}_{auc2*1000:03.0f}_{err:.1f}d"
    cut = str((today - pd.Timedelta(days=WIN)).date())
    pkg = dict(kind="seq", name=name, win=WIN, cut=cut, trained_at=str(args.as_of),
               p2=p2, src=src, cols=cols, metrics=stats, experiment=exp)
    bundle = dict(models=models, avg="weighted", weights=list(weights(exp)), cols=cols, cut=cut,
                  preprocessing=state, experiment=exp)
    directory = HERE.parent / "weights"
    for filename, obj in [(name + "_models.pkl", bundle), (name + ".pkl", pkg), ("shape.pkl", shape)]:
        atomic_write(directory / filename, pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL))
    line = f'MODEL_NAME = "{name}"'
    print(f"{exp} -> {directory}\n{line}")
    if args.write_version:
        path = HERE.parent / "version.py"
        content, n = re.subn(r'(?m)^MODEL_NAME = "[^"\r\n]+"', line, path.read_bytes().decode("utf-8"))
        if n != 1:
            raise ValueError("无法唯一定位 MODEL_NAME")
        atomic_write(path, content.encode("utf-8"))
    return {"experiment": exp, "name": name, "metrics": stats, "shape": shape}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--anime-db", default="data/anime_v2.db")
    parser.add_argument("--index-db", default="data/heat_index_v2.db")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    parser.add_argument("--promote", nargs="?", const="auto", metavar="EXPERIMENT")
    parser.add_argument("--write-version", action="store_true")
    parser.add_argument("--jobs", type=int, default=min(cpu_count(), 6))
    args = parser.parse_args(argv)
    if args.write_version and not args.promote:
        parser.error("--write-version 需要 --promote")
    today = pd.Timestamp(args.as_of)
    df = load_data(args.anime_db, args.index_db, today)
    df["mature"] = (df.sd <= today - pd.Timedelta(days=WIN)) & df.status.isin(
        ["sequel", "announced", "unannounced"])
    y = df.ad.notna().to_numpy(dtype=int)
    raw, configs = raw_features(df)
    if args.promote and args.promote != "auto" and args.promote not in configs:
        parser.error("未知实验，可选 " + ", ".join(configs))
    report = evaluate(df, raw, y, configs, args.jobs)
    report.update(as_of=str(args.as_of), anime_db=args.anime_db, index_db=args.index_db)
    path = HERE.parents[1] / "cache" / "reports" / f"kizashi_v2_ablation_{args.as_of}.json"

    def save():
        atomic_write(path, json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"))

    save()
    print(f"winner={report['winner']}  {path}", flush=True)
    if args.promote:
        exp = report["winner"] if args.promote == "auto" else args.promote
        report["promotion"] = promote(df, raw, y, exp, configs[exp], args)
        save()


if __name__ == "__main__":
    main()
