"""Kizashi 2.4 消融实验。默认只写战报，--promote 才导出模型。"""
from __future__ import annotations

import argparse
import json
import pickle
import re
import warnings
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
from joblib import Parallel, cpu_count, delayed, parallel_config
from scipy.optimize import minimize
from sklearn.ensemble import ExtraTreesClassifier, HistGradientBoostingClassifier
from sklearn.feature_selection import VarianceThreshold
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import RepeatedStratifiedKFold, StratifiedKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import SplineTransformer, StandardScaler
from threadpoolctl import threadpool_limits

from . import cure, legacy_train as legacy
from .entities import normalize_producers
from .legacy_shape import Q_PRIOR
from .tail import estimate_tail

HERE = Path(__file__).resolve().parent
DEFAULT_VERSION_PREFIX = "2.4kizashi_"
REPORT = HERE.parents[1] / "cache" / "reports" / "kizashi_lab_report.json"
SEQ = legacy.train_seq
BASE = ("drive", "mal_score", "sm_prime", "sm_cnt",
        *("sm_" + k for k in SEQ.SM_GROUPS), *("tg_" + k for k in SEQ.TAG_GROUPS),
        "tg_cnt", "bili_yr", "pixiv_yr")
CROSS = ("log_mal_members", "mal_members_yr", "mal_score_yr", "log_anilist_pop",
         "anilist_fav_ratio", "global_heat_mean", "global_heat_min", "global_heat_spread",
         "bili_vs_mal_gap", "pixiv_vs_mal_gap")
COMMITTEE = ("studio_te", "studio_n_log", "producer_count", "producer_te_mean",
             "producer_te_max", "has_investor", "has_publisher", "has_broadcaster")
SOURCE = ("is_original", "is_original_2cour", "is_original_closed", "is_original_open",
          "is_manga", "source_releasing", "source_finished", "log_source_volumes", "source_vol_per_ep")
PLATFORM = ("sm_netflix", "sm_crunchyroll", "sm_west_ratio", "is_spring_fall", "is_split_cour")
ANIME_DEFAULTS = {"is_multimedia_ip": 0.0, "jp_commercial_tier": 1.0, "production_cost_tier": 2.0,
                  "source_hiatus_or_axed": 0.0}
INCREASING = cure.INCREASING | {
    "jp_commercial_tier", "roi_jp_ratio", "roi_west_ratio", "roi_global_ratio",
    "v2_up_count_yr", "v2_heat_score_yr", "v2_season_pct",
    "sm_west_yr", "remaining_cour_capacity", "publisher_ln_pipeline",
}
V2 = ("v2_season_pct", "v2_heat_score_yr", "v2_up_count_yr", "v2_video_count_yr",
      "log_v2_up_count", "v2_global_heat_mean", "adapted_complete", "story_closed",
      "is_isekai", "novel_x_west", *ANIME_DEFAULTS,
      "roi_jp_ratio", "roi_west_ratio", "roi_global_ratio", "global_heat_mean_clean",
      "sm_west_yr", "remaining_cour_capacity", "publisher_ln_pipeline")
ALL = BASE + CROSS + COMMITTEE + SOURCE + PLATFORM + V2
# 预先固定，避免在外折上反复选列。
CORE_FEATS = ("drive", "mal_score", "bili_yr", "pixiv_yr", "sm_cnt", "tg_cnt",
              "log_mal_members", "mal_members_yr", "mal_score_yr", "log_anilist_pop",
              "anilist_fav_ratio", "global_heat_mean", "global_heat_min",
              "global_heat_spread", "studio_te", "studio_n_log", "producer_count",
              "producer_te_mean", "producer_te_max", "has_investor", "has_publisher",
              "is_original", "is_original_2cour", "is_manga", "source_releasing",
              "source_finished", "log_source_volumes", "source_vol_per_ep", "sm_west_ratio") + V2
RANKS = {"bili_yr": "bili_yr", "pixiv_yr": "pixiv_yr",
         "sm_west_yr": "sm_west",
         "mal_members_yr": "log_mal_members", "mal_score_yr": "mal_score",
         "anilist_pop_yr": "log_anilist_pop", "v2_heat_score_yr": "v2_heat_score",
         "v2_up_count_yr": "v2_up_count", "v2_video_count_yr": "v2_video_count"}
SPLITS = {"oof_ever": .2, "time_23": .4, "recent_25": .4}
FIELDS = ("auc", "brier", "logloss", "ece10")


def add_heat(x, df, con, cutoff):
    day = str(pd.Timestamp(cutoff).date())
    fields = ["v2_season_pct", "v2_heat_score", "v2_up_count", "v2_video_count",
              "char_heat_max", "char_rank_count"]
    x[fields] = 0.0
    schema = cure.table_schema(con, "ranking_entry", "ranking_run")
    if schema:
        heat = pd.read_sql_query(f"""
            SELECT e.anime_id,
                   MAX(e.season_pct) FILTER (WHERE e.entity_type='anime') AS v2_season_pct,
                   MAX(e.score) FILTER (WHERE e.entity_type='anime') AS v2_heat_score,
                   MAX(e.up_count) FILTER (WHERE e.entity_type='anime') AS v2_up_count,
                   MAX(e.video_count) FILTER (WHERE e.entity_type='anime') AS v2_video_count,
                   MAX(e.season_pct) FILTER (WHERE e.entity_type<>'anime') AS char_heat_max,
                   COUNT(DISTINCT e.entity_id) FILTER (WHERE e.entity_type<>'anime') AS char_rank_count
            FROM {schema}.ranking_entry e JOIN {schema}.ranking_run r ON r.run_id=e.run_id
            WHERE r.period_type='seasonal' AND r.is_current=1 AND r.status<>'draft'
              AND r.season<=substr(?,1,7) AND e.anime_id IS NOT NULL
            GROUP BY e.anime_id
        """, con, params=(day,), index_col="anime_id")
        for field in fields:
            x[field] = df.anime_id.map(heat[field]).fillna(0.0)
    else:
        schema = cure.table_schema(con, "current_anime_rank")
        if schema:
            columns = {row[1] for row in con.execute(f"PRAGMA {schema}.table_info(current_anime_rank)")}
            key = next((k for k in ("anime_id", "bgm_id") if k in columns), None)
            pct = next((k for k in ("season_pct", "season_heat_pct") if k in columns), None)
            if key and pct:
                where = "WHERE season<=substr(?,1,7)" if "season" in columns else ""
                rows = con.execute(f"SELECT {key}, MAX({pct}) FROM {schema}.current_anime_rank "
                                   f"{where} GROUP BY {key}", (day,) if where else ())
                x["v2_season_pct"] = df[key].map(dict(rows)).fillna(0.0)
    x["season_heat_pct"] = x["v2_season_pct"]
    x["log_v2_up_count"] = np.log1p(x["v2_up_count"].clip(lower=0))


def add_fundamentals(x, df, con):
    columns = {row[1] for row in con.execute("PRAGMA main.table_info(anime)")}
    defaults = {**ANIME_DEFAULTS, "adapted_volumes": 0.0}
    fields = [name for name in defaults if name in columns]
    for name, default in defaults.items():
        x[name] = default
    if not fields:
        return
    key = "anime_id" if "anime_id" in columns else "id"
    data = pd.read_sql_query(f"SELECT {key}, {', '.join(fields)} FROM main.anime",
                             con, index_col=key)
    for name in fields:
        values = pd.to_numeric(df.anime_id.map(data[name]), errors="coerce")
        if name == "production_cost_tier":
            values = values.where(values > 0)
        x[name] = values.fillna(defaults[name])


def publisher_ln_pipeline(df, is_novel):
    producers = df.producers.map(normalize_producers)
    history = defaultdict(list)
    for sd, members in zip(df.sd[is_novel], producers[is_novel]):
        for member in members:
            history[member].append(sd)
    for dates in history.values():
        dates.sort()

    # 两端均取左插入点，计入第 1095 天，排除同日开播的所有作品。
    counts = []
    for sd, members in zip(df.sd, producers):
        start = sd - pd.Timedelta(days=1095)
        counts.append(max((bisect_left(history[m], sd) - bisect_left(history[m], start)
                           for m in members), default=0))
    return np.log1p(counts)


def raw_features(df, args, cutoff):
    """快照按字段取最后一个非空值。监督名单留在 df，raw 只返回浮点列。"""
    index_db = getattr(args, "index_db", None)
    snapshots = cure.snapshots_at(df, args.anime_db, cutoff, index_db)
    sm, tg = df.streaming.map(SEQ._lst), df.tags.map(SEQ._lst)
    x = pd.DataFrame({
        "drive": df.anime_drive.map({**SEQ.DRIVE, "SS": 4}).fillna(0),
        "sm_prime": sm.map(lambda row: int("Amazon Prime Video" in row)),
        "sm_cnt": sm.map(len), "tg_cnt": tg.map(len),
        "producer_count": df.producers.map(len),
        "is_spring_fall": df.sd.dt.month.isin([4, 5, 6, 10, 11, 12]),
    })
    for prefix, items, groups in [("sm_", sm, SEQ.SM_GROUPS), ("tg_", tg, SEQ.TAG_GROUPS)]:
        for name, group in groups.items():
            x[prefix + name] = [len(set(row) & group) for row in items]
    for cat in ("investor", "publisher", "broadcaster"):
        x["has_" + cat] = [cat in row for row in df.prod_cats]
    src = df.source_type.fillna("").astype(str)
    x["is_original"] = src.str.contains("原创|Original", case=False)
    x["is_original_2cour"] = x.is_original & df.episodes.ge(20)
    x["is_manga"] = src.str.contains("漫画|Manga", case=False)
    x["is_novel"] = src.str.contains("小说|Novel", case=False)
    x["publisher_ln_pipeline"] = publisher_ln_pipeline(df, x.is_novel)
    x["is_isekai"] = df.tags.fillna("").astype(str).str.contains("异世界|转生|穿越|魔王|勇者|冒险者")
    x["is_game"] = src.str.contains("游戏|Game", case=False)
    x["source_releasing"] = snapshots.work_status.eq("RELEASING")
    x["source_finished"] = snapshots.work_status.eq("FINISHED")
    volumes = pd.to_numeric(snapshots.work_volumes, errors="coerce").clip(lower=0)
    x["log_source_volumes"] = np.log1p(volumes)
    x["source_vol_per_ep"] = volumes / df.episodes.where(df.episodes > 0)
    western = re.compile(r"netflix|crunchyroll|amazon|prime video|disney|hulu|hidive|funimation", re.I)
    for brand in ("netflix", "crunchyroll"):
        x["sm_" + brand] = [any(brand in str(v).lower() for v in row) for row in sm]
    x["sm_west_ratio"] = [sum(bool(western.search(str(v))) for v in row) / max(len(row), 1)
                          for row in sm]
    df["directors"] = [tuple(sorted({s.strip() for s in re.split(r"[/、,]", value) if s.strip()}))
                       for value in df.director.fillna("")]
    with cure.open_compat_ro(args.anime_db, index_db) as con:
        add_heat(x, df, con, cutoff)
        add_fundamentals(x, df, con)
    adapted = x.pop("adapted_volumes")
    cours = (pd.to_numeric(df.episodes, errors="coerce") / 12.0).clip(lower=0.5)
    eligible = (x.is_manga | x.is_novel) & ~x.is_original & adapted.gt(0)
    capacity = (volumes - adapted) / (adapted / cours).clip(lower=1.0)
    x["remaining_cour_capacity"] = capacity.clip(0.0, 3.0).where(eligible).fillna(0.0)
    x["is_split_cour"] = df.is_split_cour.astype(float)
    x["is_original_closed"] = x["is_original"] & df.story_open.eq(0)
    x["is_original_open"] = x["is_original"] & df.story_open.eq(1)
    complete = df.get("adapted_complete", pd.Series(0, index=df.index))
    x["adapted_complete"] = pd.to_numeric(complete, errors="coerce").eq(1).fillna(False).astype(float)
    x["story_closed"] = np.maximum(x["is_original_closed"], x["adapted_complete"])
    x["tv_station_count"] = df.tv_station_count.astype(float)
    x["is_nhk"] = df.broadcast_slot.fillna("").str.contains("NHK", case=False)
    x["is_weekend_slot"] = df.broadcast_day.fillna("").str.contains("星期六|星期日")
    x["episodes_log"] = np.log1p(pd.to_numeric(df.episodes, errors="coerce").clip(lower=0))
    x["is_2cour"] = pd.to_numeric(df.episodes, errors="coerce").ge(20)
    cure.add_metrics(x, snapshots)
    x["anilist_fav_ratio"] = x.pop("_al_fav") / x.log_anilist_pop.clip(lower=1)
    for col in ("log_mal_members", "log_anilist_pop"):
        x[col] = np.log1p(x[col].clip(lower=0))
    return x.astype(float).replace([np.inf, -np.inf], np.nan)


def design(df, raw, tr, te, event):
    """局部索引 [train, test]。内折编码器只接触训练标签。"""
    idx = np.r_[tr, te]
    train = np.arange(len(tr))
    test = np.arange(len(tr), len(idx))
    x = raw.iloc[idx].reset_index(drop=True)
    # 分位计算沿用原填充规则，仅在计算无稀释均值时排除原始缺失的区域。
    west_cols = ["mal_members_yr", "anilist_pop_yr"]
    west_missing = x[[RANKS[col] for col in west_cols]].isna()
    west_missing.columns = west_cols
    heat_cols = ["bili_yr", "pixiv_yr", "mal_members_yr"]
    missing = x[[RANKS[col] for col in heat_cols]].isna()
    missing.columns = heat_cols
    clean_missing = pd.DataFrame({
        "bili_yr": missing["bili_yr"],
        "pixiv_yr": missing["pixiv_yr"],
        "west_pop_yr": west_missing["mal_members_yr"] & west_missing["anilist_pop_yr"],
    })
    med = x.iloc[train].median().fillna(0)
    x = x.fillna(med)
    state = dict(medians=med.to_dict(), ranks={}, alpha=legacy.ALPHA, rank_sources=RANKS)
    dates = pd.DatetimeIndex(df.sd.iloc[idx])
    years = dates.year.to_numpy()
    ref_rows = {}
    for yr in np.unique(years):
        rows = train[years[train] == yr]
        if not len(rows):
            # 未见年份只借用同期可见特征，训练年份仍严格限于训练折。
            rows = np.flatnonzero(years == yr)
            if len(rows) < 15:
                end = dates[rows].max()
                rows = np.flatnonzero((dates > end - pd.DateOffset(months=12)) & (dates <= end))
                if len(rows) < 15:
                    rows = train
        ref_rows[yr] = rows
    for col, source in RANKS.items():
        v = x[source].to_numpy()
        refs = {yr: np.sort(v[rows]) for yr, rows in ref_rows.items()}
        refs[None] = np.sort(v[train])
        state["ranks"][col] = refs
        ranks = np.empty(len(v))
        for yr in ref_rows:
            mask = years == yr
            ref = refs[yr]
            a, b = ref.searchsorted(v[mask]), ref.searchsorted(v[mask], side="right")
            ranks[mask] = (a + b + (b > a)) / (2 * len(ref))
        x[col] = ranks
    x["west_pop_yr"] = x[west_cols].mask(west_missing).mean(axis=1).fillna(0.5)
    x["novel_x_west"] = x.is_novel * x.west_pop_yr
    x["v2_global_heat_mean"] = x[["v2_up_count_yr", "pixiv_yr", "west_pop_yr"]].mean(axis=1)
    heat = x[heat_cols]
    x["global_heat_mean"] = heat.mean(axis=1)
    x["global_heat_mean_clean"] = x[["bili_yr", "pixiv_yr", "west_pop_yr"]].mask(clean_missing).mean(axis=1).fillna(0.5)
    x["roi_jp_ratio"] = x.jp_commercial_tier / x.production_cost_tier
    x["roi_west_ratio"] = x.west_pop_yr / x.production_cost_tier
    x["roi_global_ratio"] = x.global_heat_mean / x.production_cost_tier
    x["global_heat_min"] = heat.min(axis=1)
    x["global_heat_spread"] = heat.max(axis=1) - x.global_heat_min
    x["bili_vs_mal_gap"] = x.bili_yr - x.mal_members_yr
    x["pixiv_vs_mal_gap"] = x.pixiv_yr - x.mal_members_yr
    y = event.astype(int)
    inner = list(StratifiedKFold(5, shuffle=True, random_state=17).split(train, y))
    for field, cols in [("studios", ["studio_te"]), ("directors", ["director_te"]),
                        ("producers", list(legacy.PROD[1:]))]:
        names = df[field].iloc[idx].to_numpy()
        enc = np.zeros((len(idx), 2))
        counts = np.zeros(len(idx))
        for fit, valid in [*inner, (train, test)]:
            mapping = legacy.target_map(names, y, fit)
            if field == "studios":
                freq = Counter(k for i in fit for k in names[i])
                counts[valid] = [sum(freq[k] for k in names[i]) for i in valid]
            if len(valid):
                enc[valid] = list(legacy.encode(names, valid, mapping))
        state[field] = mapping
        if field == "studios":
            state["studio_counts"] = dict(freq)
            x["studio_n_log"] = np.log1p(counts)
        x[cols] = enc[:, :len(cols)]
    return x, state


def initial_rounds():
    configs = {}
    cols = ()
    for name, group in [("R0_base", BASE), ("R1_cross_market", CROSS),
                        ("R2_committee", COMMITTEE), ("R3_source", SOURCE),
                        ("R4_platform", PLATFORM + V2), ("R5_pruned", CORE_FEATS)]:
        cols = tuple(dict.fromkeys(cols + group)) if name != "R5_pruned" else group
        configs[name] = dict(cols=cols, weights={"hgb": .5, "et": .5})
    for name, weights in [
        ("R6_catboost", {"cat": 1.}),
        ("R7_lightgbm", {"lgb": 1.}),
        ("R8_spline_hgb", {"spline": .35, "hgb": .65}),
        ("R9_blend_cat_hgb", {"cat": .5, "hgb": .5}),
        ("R10_blend_cat_lgb_lr", {"cat": .45, "lgb": .30, "lr": .25}),
        ("R11_blend_cat_et_hgb", {"cat": .4, "et": .3, "hgb": .3}),
    ]:
        configs[name] = dict(cols=CORE_FEATS, weights=weights)
    return configs


def fit_models(cfg, x, w):
    pos, neg = np.flatnonzero(w > 0), np.flatnonzero(w < 1)
    data = x.iloc[np.r_[pos, neg]]
    y = np.r_[np.ones(len(pos), int), np.zeros(len(neg), int)]
    sw = np.r_[w[pos], 1 - w[neg]]
    reg = cfg.get("regularized", False)
    models = []
    for kind in cfg["weights"]:
        params = {"sample_weight": sw}
        if kind == "cat":
            from catboost import CatBoostClassifier
            model = CatBoostClassifier(depth=3 if reg else 4, iterations=200 if reg else 400,
                                       learning_rate=.04, l2_leaf_reg=10 if reg else 5, verbose=0, random_seed=0,
                                       thread_count=1, allow_writing_files=False)
        elif kind == "lgb":
            from lightgbm import LGBMClassifier
            model = LGBMClassifier(max_depth=3, num_leaves=7, n_estimators=250, learning_rate=.04,
                                   min_child_samples=25 if reg else 20, subsample=.8, subsample_freq=1,
                                   colsample_bytree=.5, reg_lambda=2., verbose=-1, n_jobs=1,
                                   random_state=0)
        elif kind == "hgb":
            model = HistGradientBoostingClassifier(
                max_depth=3, learning_rate=.05, l2_regularization=3.0 if reg else 1.5,
                min_samples_leaf=30 if reg else 20,
                monotonic_cst=[int(c in INCREASING) for c in x],
                early_stopping=False, random_state=0)
        elif kind == "et":
            model = ExtraTreesClassifier(n_estimators=400, min_samples_leaf=15 if reg else 5,
                                         criterion="log_loss", random_state=0, n_jobs=1)
        else:
            # 历史折可能整列缺失，填充后常量列没有可用的样条节点区间。
            transforms = ([VarianceThreshold(), SplineTransformer(n_knots=4, degree=2)]
                          if kind == "spline" else [StandardScaler()])
            model = make_pipeline(*transforms, LogisticRegression(max_iter=1500))
            params = {"logisticregression__sample_weight": sw}
            if kind == "lr":
                params["standardscaler__sample_weight"] = sw
        models.append(model.fit(data, y, **params))
    return models


def predict(cfg, models, x):
    p = np.zeros(len(x))
    for (kind, weight), model in zip(cfg["weights"].items(), models):
        kwargs = {"thread_count": 1} if kind == "cat" else {}
        p += weight * model.predict_proba(x, **kwargs)[:, 1]
    return np.clip(p, cure.EPS, 1 - cure.EPS)


HEAT_MODIFIERS = ("global_heat_mean", "global_heat_mean_clean", "west_pop_yr", "v2_global_heat_mean")


def has_heat(cols):
    return any(c in cols for c in HEAT_MODIFIERS)


def modifiers(x):
    """仅使用当前配置保留的列，缺失热度取中性值。"""
    heat = np.full(len(x), 0.5)
    for col in HEAT_MODIFIERS:
        if col in x:
            values = x[col].to_numpy(float, na_value=np.nan)
            heat = np.where(np.isfinite(values), values, heat)
    orig = x.get("is_original", x.get("is_original_closed"))
    z1 = np.zeros(len(x)) if orig is None else orig.to_numpy(float, na_value=0.)
    return np.column_stack([heat - 0.5, z1])


def survival(theta, length, t, z, tail):
    if z is None:
        return cure.remain_share(theta, length, t, tail)
    # shape_cdf 的第一维允许按行广播 logit。
    return cure.remain_share((theta[0] + z @ theta[5:], *theta[1:5]), length, t, tail)


def conditional_shape(theta, u, event, t, length, z, tail):
    times = np.stack([np.where(event, t - 3.5, t), np.where(event, t + 3.5, t)])

    def loss(th):
        lo, hi = survival(th, length, times, z, tail)
        hits = np.log(u[event]) + np.log(np.maximum((lo - hi)[event], cure.EPS))
        cens = np.log1p(-u[~event] * (1 - lo[~event]))
        prior = ((th[0] - Q_PRIOR[0]) / Q_PRIOR[1]) ** 2 + th[5:] @ th[5:]
        return .5 * prior - hits.sum() - cens.sum()

    bounds = [(-6., 6.), (-6., 365.), (0., 6.), (0., 10.), (-3., 1.5), (-5., 5.), (-5., 5.)]
    for method in ("L-BFGS-B", "Powell"):
        res = minimize(loss, theta, method=method, bounds=bounds, options={"maxiter": 150})
        if res.success and np.isfinite(res.fun):
            best = res.x if res.fun <= loss(theta) else theta
            return best, float(-loss(best) / len(u))
    raise RuntimeError(f"条件时间曲线拟合失败 {res.message}")


def fit_em(cfg, x, event, t, length, tail):
    conditional = cfg.get("conditional", False)
    z = modifiers(x) if conditional else None
    theta = np.r_[cure.THETA0, 0., 0.] if conditional else cure.THETA0.copy()
    w = np.where(event, 1., np.where(t > cure.WIN, .05, .3 * survival(theta, length, t, z, tail)))
    history = []
    for step in range(10):
        models = fit_models(cfg, x, w)
        u = predict(cfg, models, x)
        if conditional:
            theta, ll = conditional_shape(theta, u, event, t, length, z, tail)
        else:
            theta, ll = cure.fit_shape(theta, u, event, t, length, tail)
        us = u * survival(theta, length, t, z, tail)
        updated = np.where(event, 1., us / (1 - u + us))
        delta = float(np.mean(np.abs(updated[~event] - w[~event])))
        if not np.isfinite([ll, delta, *theta]).all():
            raise ValueError("EM 参数或似然非有限")
        history.append(dict(delta=delta, loglik=ll, theta=theta.tolist()))
        w = updated
        if step >= 5 and delta < 1e-4:
            break
    return models, theta, u, history


def prepare(df, raw, tr, te, cutoff):
    if np.intersect1d(tr, te).size or (df.sd.iloc[tr] > cutoff).any():
        raise ValueError("训练折包含测试行或未来样本")
    training = df.iloc[tr]
    obs = cure.observations(training, cutoff)
    if np.unique(obs[0]).size != 2:
        raise ValueError(f"{cutoff.date()} 训练集缺少类别")
    x, state = design(df, raw, tr, te, obs[0])
    tail = estimate_tail(training, cutoff)
    return (x.iloc[:len(tr)], x.iloc[len(tr):], obs, tail), state


def fit_fold(cfg, fold, horizon=None, importance_y=None):
    warnings.filterwarnings("ignore", category=FutureWarning)
    with threadpool_limits(limits=1):
        train, test, obs, tail = fold
        cols = list(cfg["cols"])
        test = test[cols]
        models, theta, _, hist = fit_em(cfg, train[cols], *obs, tail)
        p = predict(cfg, models, test)
        if horizon is not None:
            z = modifiers(test) if cfg.get("conditional") else None
            p *= 1 - survival(theta, *horizon, z, tail)
        info = dict(steps=len(hist), **hist[-1], **tail._asdict())
        if importance_y is not None:
            rng = np.random.default_rng(17)
            base = legacy.metrics(importance_y, p)["auc"]
            drops = {}
            for col in cols:
                scores = []
                for _ in range(5):
                    perm = test.assign(**{col: rng.permutation(test[col].to_numpy())})
                    scores.append(legacy.metrics(importance_y, predict(cfg, models, perm))["auc"])
                drops[col] = float(base - np.mean(scores))
            info["importance"] = dict(sorted(drops.items(), key=lambda item: -item[1])[:12])
        return p, info


def make_splits(df, raw, today, args):
    y = cure.observations(df, today)[0].astype(int)
    mature = (df.sd <= today - cure.WINDOW).to_numpy()
    old, young = np.flatnonzero(mature), np.flatnonzero(~mature)
    if np.bincount(y[old], minlength=2).min() < 5:
        raise ValueError("成熟样本正负类各需至少 5 部")
    cv = RepeatedStratifiedKFold(n_splits=5, n_repeats=3, random_state=0)
    folds = []
    for a, b in cv.split(old, y[old]):
        fold, _ = prepare(df, raw, np.r_[old[a], young], old[b], today)
        folds.append(("oof_ever", b, fold, None))
    indices = {"oof_ever": old}
    meta = {"oof_ever": dict(cutoff=str(today.date()), young_train=len(young))}
    for key, start in [("time_23", "2023-01-01"), ("recent_25", "2025-01-01")]:
        before = (df.sd < pd.Timestamp(start)).to_numpy()
        tr = np.flatnonzero(before)
        te = np.flatnonzero(~before & mature if key == "time_23" else ~before)
        if np.unique(y[te]).size != 2:
            raise ValueError(f"{key} 测试集需要正负两类样本")
        cutoff = pd.Timestamp(start) - pd.Timedelta(days=1)
        historical = raw_features(df, args, cutoff)
        historical.iloc[te] = raw.iloc[te]
        fold, _ = prepare(df, historical, tr, te, cutoff)
        horizon = None
        if key == "recent_25":
            horizon = (df.L.iloc[te].to_numpy(float), (today - df.sd.iloc[te]).dt.days.to_numpy(float))
        folds.append((key, np.arange(len(te)), fold, horizon))
        indices[key] = te
        meta[key] = dict(start=start, cutoff=str(cutoff.date()), n_train=len(tr),
                         train_pos=int(fold[2][0].sum()),
                         market_counts=historical.iloc[tr][list(RANKS.values())].count().to_dict())
    targets = {k: y[idx] for k, idx in indices.items()}
    for k, idx in indices.items():
        meta[k].update(n=len(idx), pos=int(y[idx].sum()), target=y[idx].tolist(),
                       bgm_id=df.bgm_id.iloc[idx].tolist())
        print(f"{k:12} n={len(idx)} pos={y[idx].sum()}", flush=True)
    return folds, targets, meta


def evaluate_round(cfg, folds, targets, pool):
    runs = pool(delayed(fit_fold)(cfg, fold, horizon) for _, _, fold, horizon in folds)
    row = dict(config=cfg, n_feat=len(cfg["cols"]), predictions={}, em=[])
    score = 0.
    for key, y in targets.items():
        reps = 3 if key == "oof_ever" else 1
        predictions = np.full((reps, len(y)), np.nan)
        for i, ((split, test, _, _), (p, info)) in enumerate(zip(folds, runs)):
            if key == split:
                predictions[i // 5 if reps == 3 else 0, test] = p
                row["em"].append(dict(split=key, **info))
        if not np.isfinite(predictions).all():
            raise ValueError(f"{key} 预测缺失或非有限")
        avg = predictions.mean(axis=0)
        row["predictions"][key] = avg.tolist()
        m = row[key] = legacy.metrics(y, avg)
        score += SPLITS[key] * (m["auc"] - m["brier"] - .5 * m["ece10"] - .1 * m["logloss"])
        if reps == 3:
            row["repeat_auc"] = [legacy.metrics(y, p)["auc"] for p in predictions]
            row["auc_std"] = float(np.std(row["repeat_auc"]))
            score -= row["auc_std"]
    row["score"] = float(score)
    return row


PROTOCOL = (
    "标签均为截至 as_of 已官宣。oof_ever 在开播满 730 天样本上做 5×3 分层交叉验证，"
    "每折加入全部未成熟样本训练，按番平均三次 u。time_23 测试 2023 起的成熟番，使用 u。"
    "recent_25 测试 2025 起全部番，使用 u × (1 − S(已观测天数))。"
    "时间切分训练使用分界日前全部样本，标签与快照冻结到前一日，legacy 快照例外。"
    "测试快照截至 as_of。本体、制作关系与原作状态来自当前主库。"
    "未见年份按当年可见特征计算分位，不足 15 部时回看 12 个月，仍不足则用全部训练样本。"
    "三个验证集均参与选优，结果含选择偏差。"
)
RULE = ("各组取 AUC − Brier − 0.5 × ECE10 − 0.1 × LogLoss，按 OOF、时间、新番 "
        "20%、40%、40% 加权后减去三次 OOF AUC 标准差。")


def evaluate(df, raw, today, args):
    folds, targets, meta = make_splits(df, raw, today, args)
    configs = initial_rounds()
    results = {}
    report = dict(as_of=str(today.date()), n=len(df), seed=0, alpha=legacy.ALPHA,
                  anime_db=str(args.anime_db),
                  protocol=PROTOCOL, selection=RULE, splits=meta, results=results,
                  pruned=[c for c in ALL if c not in CORE_FEATS])
    checks = []
    if len(BASE) != 18:
        checks.append(f"当前 S0 基础列数为 {len(BASE)}，预期 18，请核对平台和标签分组。")
    if str(today.date()) == "2026-12-15":
        for key, expected in zip(SPLITS, (903, 252, 267)):
            if meta[key]["n"] != expected:
                checks.append(f"{key} 实际 {meta[key]['n']} 部，参考值 {expected} 部。")
        if meta["recent_25"]["pos"] != 45:
            checks.append(f"recent_25 实际正例 {meta['recent_25']['pos']} 部，参考值 45 部。")
    report["checks"] = checks
    for message in checks:
        print(message, flush=True)

    def best(names):
        return max(names, key=lambda k: results[k]["score"])

    with parallel_config(backend="loky", n_jobs=args.jobs, inner_max_num_threads=1):
        with Parallel() as pool:
            for i in range(14):
                if i == 12:
                    parent = best(list(results)[6:12])
                    configs["R12_reg_tune"] = dict(configs[parent], parent=parent, regularized=True)
                if i == 13:
                    parent = best(results)
                    configs["R13_cond_time"] = {**configs[parent], "parent": parent, "conditional": True}
                name = list(configs)[i]
                print(f"[{i+1:02}/14] {name}", flush=True)
                row = results[name] = evaluate_round(configs[name], folds, targets, pool)
                print(f"  score={row['score']:.5f}", flush=True)
    report["recent_delta"] = {k: row["recent_25"][k] - results[parent]["recent_25"][k]
                              for k in FIELDS}
    winner = report["winner"] = best(results)
    time_fold = next(f for k, _, f, _ in folds if k == "time_23")
    _, info = fit_fold(configs[winner], time_fold, importance_y=targets["time_23"])
    report["top12"] = info["importance"]
    return report

def promote(df, raw, today, args, report):
    winner = report["winner"]
    row = report["results"][winner]
    cfg = row["config"]
    mature = (df.sd <= today - cure.WINDOW).to_numpy()
    old, young = np.flatnonzero(mature), np.flatnonzero(~mature)
    p = np.full(len(df), np.nan)
    p[old] = row["predictions"]["oof_ever"]
    # 新番也交叉拟合，不能直接使用 recent_25 的观测概率。
    if len(young):
        parts = np.array_split(np.random.default_rng(0).permutation(young), min(len(young), 5))
        with parallel_config(backend="loky", n_jobs=args.jobs, inner_max_num_threads=1):
            runs = Parallel()(delayed(fit_fold)(cfg, prepare(
                df, raw, np.setdiff1d(np.arange(len(df)), te), te, today)[0]) for te in parts)
        for te, (values, _) in zip(parts, runs):
            p[te] = values
    if not np.all((p > 0) & (p < 1)):
        raise ValueError("晋级概率异常")
    # 概率和时间特征必须来自同一行，重复 MAL ID 优先保留成熟样本。
    indices = {}
    for i in np.r_[old, young]:
        mal = df.mal_id.iat[i]
        if pd.notna(mal):
            indices.setdefault(int(mal), i)
    if not indices:
        raise ValueError("没有可导出的 MAL ID")
    p2 = {mal: float(p[i]) for mal, i in indices.items()}
    cols = list(cfg["cols"])
    with threadpool_limits(limits=1):
        (x, _, obs, tail), state = prepare(df, raw, np.arange(len(df)), np.array([], int), today)
        x = x[cols]
        models, theta, u, history = fit_em(cfg, x, *obs, tail)
    trained = str(today.date())
    theta = cure.export_theta(theta)
    shape = dict(kind="conditional", theta=theta.tolist(), u0=float(np.median(u)),
                 trained_at=trained, n=len(df), loglik=history[-1]["loglik"], **tail._asdict())
    m = row["oof_ever"]
    stats = dict(m, auc_all=m["auc"], brier_all=m["brier"], n_train=len(df),
                 pos=int(obs[0].sum()), n_feat=len(cols), n_oof=len(old), n_p2=len(p2))
    prefix = getattr(args, "version_prefix", DEFAULT_VERSION_PREFIX)
    version = f"{prefix}{winner}_f{len(cols)}_{m['auc']*1000:03.0f}_{trained}"
    pkg = dict(kind="seq", name=version, win=cure.WIN, cut=trained, trained_at=trained,
               p2=p2, src=dict.fromkeys(p2, "oof"), cols=cols, metrics=stats, experiment=winner)
    z = modifiers(x)
    pkg["modifiers"] = {mal: z[i].tolist() for mal, i in indices.items()}
    bundle = dict(models=models, avg="weighted", weights=list(cfg["weights"].values()),
                  cols=cols, cut=trained, preprocessing=state, experiment=winner, config=cfg,
                  shape=shape, em_theta=theta.tolist())
    directory = HERE.parent / "weights"
    files = {directory / filename: pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
             for filename, obj in [(version + "_models.pkl", bundle), (version + ".pkl", pkg),
                                   ("shape.pkl", shape)]}
    if args.write_version:
        path = HERE.parent / "version.py"
        content, n = re.subn(r'(?m)^MODEL_NAME = "[^"\r\n]+"', f'MODEL_NAME = "{version}"',
                             path.read_bytes().decode("utf-8"))
        if n != 1:
            raise ValueError("无法唯一定位 MODEL_NAME")
        files[path] = content.encode("utf-8")
    for path, payload in files.items():
        legacy.atomic_write(path, payload)
    print(f"MODEL_NAME = {version}", flush=True)
    return dict(name=version, metrics=stats, shape=shape, em=history,
                fixed_refit=False, write_version=args.write_version)


def markdown(report):
    results = report["results"]
    winner = report["winner"]
    lines = [f"# Kizashi 2.4 实验战报 · {report['as_of']}", "",
             f"**胜出模型** `{winner}`，综合分 {results[winner]['score']:.6f}。", "",
             PROTOCOL, "", RULE, ""]
    for message in report["checks"]:
        lines.extend([f"> {message}", ""])
    for key in SPLITS:
        meta = report["splits"][key]
        lines.extend([f"## {key} · n={meta['n']} · 正例 {meta['pos']}", "",
                      "| Experiment             |  F |     AUC |   Brier | LogLoss |   ECE10 |   Score |",
                      "|:-----------------------|---:|--------:|--------:|--------:|--------:|--------:|"])
        for name, row in results.items():
            values = [row[key][k] for k in FIELDS] + [row["score"]]
            lines.append(f"| {name:<22} | {row['n_feat']:2} | " +
                         " | ".join(f"{v:7.5f}" for v in values) + " |")
        lines.append("")
    delta = report["recent_delta"]
    lines.extend(["## 消融与调优", "",
                  "R5 预设剪枝列为 " + "、".join(report["pruned"]) + "。", "",
                  f"R12 加强 {results['R12_reg_tune']['config']['parent']} 的正则化。", "",
                  f"R13 相对 {results['R13_cond_time']['config']['parent']} 的新番变化为 "
                  f"LogLoss {delta['logloss']:+.6f}，ECE10 {delta['ece10']:+.6f}，负值表示改善。", "",
                  "R13 用热度与原创标记调整时间曲线。晋级时保留七个参数和每部番的条件特征。", "",
                  "## 胜出模型 Top 12", "",
                  "在 time_23 测试集逐列置换五次，按平均 AUC 降幅排序。", "",
                  "| 特征 | AUC 降幅 |", "|:---|---:|"])
    lines.extend(f"| {col} | {value:+.6f} |" for col, value in report["top12"].items())
    if "promotion" in report:
        lines.extend(["", f"已导出 `{report['promotion']['name']}`。"])
    return "\n".join(lines) + "\n"


def save(report):
    payload = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    legacy.atomic_write(REPORT, payload.encode("utf-8"))
    legacy.atomic_write(REPORT.with_suffix(".md"), markdown(report).encode("utf-8"))


def main(argv=None):
    warnings.filterwarnings("ignore", category=FutureWarning)
    parser = argparse.ArgumentParser(description=__doc__)
    cure.add_db_args(parser)
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    parser.add_argument("--jobs", type=int, default=min(cpu_count(), 6))
    parser.add_argument("--promote", action="store_true")
    parser.add_argument("--version-prefix", default=DEFAULT_VERSION_PREFIX,
                        help="导出模型版本前缀，默认 %(default)s")
    parser.add_argument("--write-version", action="store_true")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"\d+\.\d[a-z]+_", args.version_prefix):
        parser.error(f"--version-prefix 格式应为版本号、小写模型名和下划线，例如 {DEFAULT_VERSION_PREFIX}")
    if args.write_version and not args.promote:
        parser.error("--write-version 需要 --promote")
    if not args.jobs:
        parser.error("--jobs 不能为 0")
    today = pd.Timestamp(args.as_of)
    df = cure.load_data(args.anime_db, today, args.index_db)
    raw = raw_features(df, args, today)
    report = evaluate(df, raw, today, args)
    save(report)
    print(markdown(report), flush=True)
    print(REPORT, flush=True)
    if args.promote:
        report["promotion"] = promote(df, raw, today, args, report)
        save(report)


if __name__ == "__main__":
    main()
