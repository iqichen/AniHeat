"""Single-round Kizashi 2.4 co-evolution runner.

Each round:
  1. Trains & evaluates the exact feature list once (oof_ever, time_23, recent_25).
  2. Runs permutation importance on oof_ever + recent_25 to flag weakest features to drop.
  3. Prints Top 8 False Positives & Top 8 False Negatives to diagnose what new field to add next.
"""
from __future__ import annotations

import argparse
import json
import warnings
from datetime import date

import numpy as np
import pandas as pd
from joblib import Parallel, cpu_count, parallel_config

from . import lab

BLENDS = {
    "hgb_et": {"hgb": 0.5, "et": 0.5},
    "hgb_et_cat": {"hgb": 0.4, "et": 0.3, "cat": 0.3},
    "hgb50_et25_cat25": {"hgb": 0.50, "et": 0.25, "cat": 0.25},
    "hgb_et_lgb": {"hgb": 0.4, "et": 0.3, "lgb": 0.3},
    "quad": {"hgb": 0.35, "et": 0.25, "cat": 0.2, "lgb": 0.2},
}

GOLDEN_R1 = [
    "drive", "mal_score", "sm_cnt", "sm_west", "sm_cn",
    "tg_热血战斗", "tg_恋爱", "tg_百合", "tg_校园", "tg_国产", "tg_cnt",
    "bili_yr", "pixiv_yr",
    "global_heat_mean", "log_mal_members", "producer_te_mean",
    "log_source_volumes", "has_publisher",
]


def _print_errors(df: pd.DataFrame, idx: np.ndarray, probs: list[float], label: str, event: np.ndarray, T: np.ndarray, top_k: int = 8):
    sub = df.iloc[idx].copy()
    sub["p"] = np.asarray(probs, float)
    sub["y"] = event[idx].astype(int)
    sub["T_obs"] = T[idx]
    mature = sub[sub["T_obs"] >= 730] if label == "oof_ever" else sub
    fp = mature[mature["y"] == 0].sort_values("p", ascending=False).head(top_k)
    fn = sub[sub["y"] == 1].sort_values("p", ascending=True).head(top_k)

    print(f"\n--- Top {top_k} False Positives ({label}) ---")
    for _, r in fp.iterrows():
        sd_s = r["sd"].strftime("%Y-%m") if pd.notna(r.get("sd")) else "?"
        drv = r.get("anime_drive")
        drv_s = "?" if pd.isna(drv) or not drv else str(drv)
        src_s = "?" if pd.isna(r.get("source_type")) or not r.get("source_type") else str(r.get("source_type"))
        print(f"  p={r['p']:.3f} | {sd_s} | {src_s:3s} | eps={str(r.get('episodes') or '?'):>4s} | drv={drv_s:2s} | {r.get('name_cn') or r.get('bgm_id') or r.get('anime_id')}")
    print(f"\n--- Top {top_k} False Negatives ({label}) ---")
    for _, r in fn.iterrows():
        gap = int((r["ad"] - r["ed"]).days) if pd.notna(r["ad"]) and pd.notna(r["ed"]) else -999
        sd_s = r["sd"].strftime("%Y-%m") if pd.notna(r.get("sd")) else "?"
        drv = r.get("anime_drive")
        drv_s = "?" if pd.isna(drv) or not drv else str(drv)
        src_s = "?" if pd.isna(r.get("source_type")) or not r.get("source_type") else str(r.get("source_type"))
        print(f"  p={r['p']:.3f} | {sd_s} | {src_s:3s} | eps={str(r.get('episodes') or '?'):>4s} | drv={drv_s:2s} | gap={gap:4d}d | {r.get('name_cn') or r.get('bgm_id') or r.get('anime_id')}")


def _print_importance(df: pd.DataFrame, raw: pd.DataFrame, cols: list[str], cfg: dict, event: np.ndarray, T: np.ndarray):
    idx = np.arange(len(df))
    x, _ = lab.design(df, raw, idx, np.array([], int), event)
    x = x[cols]
    tail = lab.estimate_tail(df, df.attrs["as_of"])
    models = lab.fit_em(cfg, x, event, T, df["L"].to_numpy(), tail)[0]
    from sklearn.metrics import roc_auc_score
    mature = T >= 730
    xm, ym = x.iloc[mature].copy(), event[mature].astype(int)
    base_auc = roc_auc_score(ym, lab.predict(cfg, models, xm))
    rng = np.random.default_rng(0)
    rows = []
    et_imp = getattr(models[1], "feature_importances_", np.zeros(len(cols))) if len(models) > 1 else np.zeros(len(cols))
    for i, c in enumerate(cols):
        drops = []
        for _ in range(5):
            xp = xm.copy()
            xp[c] = rng.permutation(xp[c].to_numpy())
            drops.append(base_auc - roc_auc_score(ym, lab.predict(cfg, models, xp)))
        rows.append((c, float(np.mean(drops)), float(et_imp[i])))
    rows.sort(key=lambda r: r[1])
    print("\n--- Feature Importance (sorted weakest -> strongest; top rows = DROP candidates) ---")
    for c, perm, imp in rows:
        flag = " <-- WEAK / DROP?" if perm <= 0.0005 else ""
        print(f"  {c:22s}: perm_Δauc={perm:+.5f}  et_imp={imp:.4f}{flag}")


def main(argv=None):
    warnings.filterwarnings("ignore", category=FutureWarning)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--name", default="R2_round")
    p.add_argument("--base", default=",".join([*GOLDEN_R1, *lab.V2]))
    p.add_argument("--blend", choices=BLENDS, default="hgb_et")
    p.add_argument("--regularized", action="store_true")
    p.add_argument("--add", default="")
    p.add_argument("--drop", default="")
    p.add_argument("--as-of", type=date.fromisoformat, default=date(2026, 12, 15))
    lab.cure.add_db_args(p)
    p.add_argument("--jobs", type=int, default=min(cpu_count(), 6))
    p.add_argument("--leave-one-out", action="store_true", help="Run 1-pass leave-one-out drop scan to rank weak features")
    p.add_argument("--promote", action="store_true")
    p.add_argument("--write-version", action="store_true")
    args = p.parse_args(argv)
    if args.write_version and not args.promote:
        p.error("--write-version 需要 --promote")

    cols = [c.strip() for c in args.base.split(",") if c.strip()]
    for c in [x.strip() for x in args.add.split(",") if x.strip()]:
        if c not in cols:
            cols.append(c)
    drops = {x.strip() for x in args.drop.split(",") if x.strip()}
    cols = [c for c in cols if c not in drops]

    today = pd.Timestamp(args.as_of)
    df = lab.cure.load_data(args.anime_db, today, args.index_db)
    raw = lab.raw_features(df, args, today)
    folds, targets, meta = lab.make_splits(df, raw, today, args)

    cfg = dict(cols=cols, weights=BLENDS[args.blend], regularized=args.regularized,
               conditional=lab.has_heat(cols))
    with parallel_config(backend="loky", n_jobs=args.jobs, inner_max_num_threads=1):
        with Parallel() as pool:
            res = lab.evaluate_round(cfg, folds, targets, pool)
            print(f"\n=== {args.name} (n={len(cols)}, score={res['score']:.6f}, auc_std={res['auc_std']:.4f}) ===")
            for s in ("oof_ever", "time_23", "recent_25"):
                d = res[s]
                print(f"  {s:10s}: auc={d['auc']:.4f} brier={d['brier']:.4f} logloss={d['logloss']:.4f} ece10={d['ece10']:.4f}")
            print("Features:", ", ".join(cols))

            loo_rows = []
            if args.leave_one_out:
                print("\n--- Leave-One-Out Feature Contribution (negative delta = helpful; positive delta = DROP candidate) ---")
                for col in cols:
                    sub_cols = [c for c in cols if c != col]
                    sub_cfg = dict(cfg, cols=sub_cols, conditional=lab.has_heat(sub_cols))
                    sub_res = lab.evaluate_round(sub_cfg, folds, targets, pool)
                    delta = sub_res["score"] - res["score"]
                    loo_rows.append((col, delta, sub_res["score"],
                                     sub_res["oof_ever"]["auc"] - res["oof_ever"]["auc"],
                                     sub_res["time_23"]["auc"] - res["time_23"]["auc"],
                                     sub_res["recent_25"]["auc"] - res["recent_25"]["auc"]))
                loo_rows.sort(key=lambda r: r[1], reverse=True)
                for col, delta, sc, da1, da2, da3 in loo_rows:
                    tag = " <-- DROP!" if delta >= -0.0002 else ""
                    print(f"  drop {col:22s}: Δscore={delta:+.6f} (score={sc:.6f}) Δauc=({da1:+.4f}, {da2:+.4f}, {da3:+.4f}){tag}")

    event = (df["ad"].notna() & (df["ad"] <= today)).to_numpy()
    T = np.where(event, (df["ad"] - df["sd"]).dt.days, (today - df["sd"]).dt.days).astype(float).clip(min=0.5)
    _print_importance(df, raw, cols, cfg, event, T)
    # Match prediction lengths cleanly to mature (oof_ever) and recent_25 masks
    oof_idx = np.flatnonzero((df["sd"] <= today - lab.cure.WINDOW).to_numpy())
    rec_idx = np.flatnonzero(df["sd"] >= pd.Timestamp("2025-01-01"))
    if len(res["predictions"]["oof_ever"]) == len(oof_idx):
        _print_errors(df, oof_idx, res["predictions"]["oof_ever"], "oof_ever", event, T, top_k=8)
    if len(res["predictions"]["recent_25"]) == len(rec_idx):
        _print_errors(df, rec_idx, res["predictions"]["recent_25"], "recent_25", event, T, top_k=6)

    out_path = lab.REPORT.with_name(f"kizashi_round_{args.name}_{args.as_of}.json")
    report = dict(as_of=str(args.as_of), winner=args.name, blend=args.blend, results={args.name: res},
                  loo=[dict(col=c, delta_score=d, score=s) for c, d, s, *_ in loo_rows])
    if args.promote:
        report["promotion"] = lab.promote(df, raw, today, args, report)
        print("\nPROMOTED:", report["promotion"]["name"])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved report -> {out_path}")


if __name__ == "__main__":
    main()
