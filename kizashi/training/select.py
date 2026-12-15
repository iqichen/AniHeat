"""Kizashi 单列前向筛选、后向剪枝与 EM Cure 融合调优。默认只写 JSON。"""
from __future__ import annotations

import argparse
import json
import warnings
from datetime import date
from itertools import product

import pandas as pd
from joblib import Parallel, cpu_count, parallel_config

from . import lab


MIN_GAIN = .0005
DROP_TOL = .0002
BLENDS = {
    "hgb50_et50": {"hgb": .5, "et": .5},
    "hgb60_et40": {"hgb": .6, "et": .4},
    "hgb40_et40_lr20": {"hgb": .4, "et": .4, "lr": .2},
    "hgb50_et30_cat20": {"hgb": .5, "et": .3, "cat": .2},
    "hgb65_lr35": {"hgb": .65, "lr": .35},
}


def deltas(row, ref):
    return dict(score=row["score"] - ref["score"],
                oof_auc=row["oof_ever"]["auc"] - ref["oof_ever"]["auc"],
                time_auc=row["time_23"]["auc"] - ref["time_23"]["auc"],
                recent_auc=row["recent_25"]["auc"] - ref["recent_25"]["auc"],
                recent_ece10=row["recent_25"]["ece10"] - ref["recent_25"]["ece10"])


def select(report, folds, targets, pool):
    configs = lab.initial_rounds()
    base = configs["R0_base"]
    candidates = [c for c in configs["R4_platform"]["cols"] if c not in base["cols"]]
    results = report["results"] = {}
    report.update(candidates=candidates, min_gain=MIN_GAIN, drop_tolerance=DROP_TOL,
                  max_passes=2, skipped=[])
    # 相同列序和模型参数的确定性实验只训练一次，保留每次决策的比较对象。
    cache = {}

    def trial(name, cfg, parent=None, threshold=None):
        key = (tuple(cfg["cols"]), tuple(cfg["weights"].items()),
               cfg.get("regularized", False), cfg.get("conditional", False))
        print(f"[{name}] n={len(cfg['cols'])}", flush=True)
        if key in cache:
            source, metrics = cache[key]
            row = dict(metrics, config=cfg, reused_from=source)
        else:
            row = lab.evaluate_round(cfg, folds, targets, pool)
            cache[key] = name, row.copy()
        results[name] = row
        msg = f"  score={row['score']:.8f}"
        if parent is not None:
            delta = deltas(row, results[parent])
            row.update(parent=parent, delta=delta)
            msg += " " + " ".join(f"Δ{k}={v:+.8f}" for k, v in delta.items())
        if threshold is not None:
            row["accepted"] = bool(threshold(row["score"]))
            msg += "  通过" if row["accepted"] else "  未通过"
        print(msg, flush=True)
        return row

    current = "R0_base"
    baseline = trial(current, base)
    cols = tuple(base["cols"])
    print(f"Stage 1 单列扫描 · 基线 {len(cols)} 列，新增候选 {len(candidates)} 列", flush=True)
    gains = {}
    for col in candidates:
        row = trial("scan_" + col, dict(base, cols=cols + (col,)), current,
                    lambda score: score > baseline["score"] + MIN_GAIN)
        if row["accepted"]:
            gains[col] = row["delta"]["score"]
    order = report["forward_order"] = sorted(gains, key=gains.get, reverse=True)
    print(f"Stage 1 贪心叠加 · 入围 {len(order)} 列", flush=True)
    for col in order:
        name = "add_" + col
        row = trial(name, dict(base, cols=cols + (col,)), current,
                    lambda score: score > results[current]["score"])
        if row["accepted"]:
            current, cols = name, row["config"]["cols"]
    report["forward_winner"] = current

    for step in (1, 2):
        print(f"Stage 2 第 {step} 轮剪枝 · {len(cols)} 列", flush=True)
        start = cols
        for col in start:
            if len(cols) == 1:
                break
            name = f"drop{step}_{col}"
            reduced = tuple(c for c in cols if c != col)
            row = trial(name, dict(base, cols=reduced), current,
                        lambda score: score >= results[current]["score"] - DROP_TOL)
            if row["accepted"]:
                current, cols = name, reduced
        if cols == start:
            break
    report.update(pruning_winner=current, golden_features=cols)
    print(f"Golden Feature Set ({len(cols)}) · {', '.join(cols)}", flush=True)

    print("Stage 3 融合权重 × 正则化 × 条件时间曲线", flush=True)
    finalists = []
    for blend, reg, cond in product(BLENDS, (False, True), (False, True)):
        name = f"select_{blend}_reg{int(reg)}_cond{int(cond)}"
        if cond and not lab.has_heat(cols) and not {"is_original", "is_original_closed"}.intersection(cols):
            reason = "已剪掉全部条件时间曲线特征"
            report["skipped"].append(dict(name=name, reason=reason))
            print(f"[{name}] 跳过 · {reason}", flush=True)
            continue
        cfg = dict(cols=cols, weights=BLENDS[blend], regularized=reg, conditional=cond)
        trial(name, cfg, current)
        finalists.append(name)
    winner = report["winner"] = max(finalists, key=lambda k: results[k]["score"])
    report["delta_vs_base"] = deltas(results[winner], baseline)
    print(f"胜出 {winner} · score={results[winner]['score']:.8f} "
          f"相对 R0 Δscore={report['delta_vs_base']['score']:+.8f}", flush=True)


def evaluate(df, raw, today, args):
    folds, targets, meta = lab.make_splits(df, raw, today, args)
    report = dict(as_of=str(today.date()), n=len(df), seed=0, alpha=lab.legacy.ALPHA,
                  anime_db=str(args.anime_db), index_db=str(args.index_db),
                  protocol=lab.PROTOCOL, selection=lab.RULE, splits=meta)
    with parallel_config(backend="loky", n_jobs=args.jobs, inner_max_num_threads=1):
        with Parallel() as pool:
            select(report, folds, targets, pool)
    return report


def save(report):
    # lab.save 还会生成硬编码 R12/R13 的 Markdown，这里仅复用其 JSON 写入方式。
    path = lab.REPORT.with_name(f"kizashi_select_{report['as_of']}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    lab.legacy.atomic_write(path, payload.encode("utf-8"))
    print(path, flush=True)


def main(argv=None):
    warnings.filterwarnings("ignore", category=FutureWarning)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--anime-db", default="data/anime.db")
    parser.add_argument("--index-db", default="data/heat_index.db")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    parser.add_argument("--jobs", type=int, default=min(cpu_count(), 6))
    parser.add_argument("--promote", action="store_true")
    parser.add_argument("--write-version", action="store_true")
    args = parser.parse_args(argv)
    if args.write_version and not args.promote:
        parser.error("--write-version 需要 --promote")
    if not args.jobs:
        parser.error("--jobs 不能为 0")
    today = pd.Timestamp(args.as_of)
    df = lab.cure.load_data(args.anime_db, args.index_db, today)
    raw = lab.raw_features(df, args, today)
    report = evaluate(df, raw, today, args)
    save(report)
    if args.promote:
        report["promotion"] = lab.promote(df, raw, today, args, report)
        save(report)


if __name__ == "__main__":
    main()
