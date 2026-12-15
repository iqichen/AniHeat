# -*- coding: utf-8 -*-
"""续作模型训练（项目里唯一的模型；版本名见 version.py）（离线工具，要 scikit-learn；服务本身不需要）。

  python -m kizashi.training.legacy_seq            # 在项目目录下，用装了 sklearn 的 Python 跑

模型说明：
- 训练集：sequel_label 里开播 ≤ 今日−730 天、status ∈ {sequel, announced, unannounced} 的番；标签 = 最终宣布续作（不限时间；auc_all 0.889 用这个标签，0.877 是两年 AUC，见下面评估）。
- 特征（方案A，18 个）：drive、MAL 分、Prime、平台数、日本/欧美/国内/港台平台数、标签 7 类命中数、标签数；
  B站热度 / Pixiv 改成「同开播年内的百分位」（防老番累积偏高）。
- 模型：HistGBDT(depth=3, max_features=0.3, drive/B站/Pixiv 单调递增) ×0.3 + ExtraTrees(500, leaf=5, mf=0.5) ×0.7。
- 输出 kizashi/weights/{MODEL_NAME}.pkl：纯 dict，{mal_id: 最终宣布续作概率（不限时间）}（包里字段名沿用 p2，不是两年概率）。训练集内的番用 5折×5次 交叉预测（防样本内过拟合），
  其余番用全量模型预测。曲线计算（kizashi.inference.build）只查这张表，不加载 sklearn；
  kizashi/weights/{MODEL_NAME}_models.pkl 另存 sklearn 模型对象，复现用。
"""
from __future__ import annotations

import json
import os
import pickle
import warnings

import numpy as np
import pandas as pd

from . import training_frame
from backend.db_v2.v2_schema import open_v2
from backend.lib.db import ANIME_DB, ensure_parent
from backend.lib import timeutil

from kizashi.version import MODEL_NAME
from ..inference.build import WEIGHTS

DB = ANIME_DB
OUT = os.path.join(WEIGHTS, f"{MODEL_NAME}.pkl")
OUT_MODELS = os.path.join(WEIGHTS, f"{MODEL_NAME}_models.pkl")
WIN = 730
DRIVE = {"C": 0, "B": 1, "A": 2, "S": 3}
HEAT = ("bili", "pixiv")
SM_GROUPS = {   # 平台按区域计数
    "jp": {"ABEMA", "U-NEXT", "dアニメストア", "niconico"},
    "west": {"Crunchyroll", "Netflix", "Disney+", "Amazon Prime Video"},
    "cn": {"B站", "爱奇艺", "腾讯视频", "优酷", "芒果TV", "AcFun"},
    "hktw": {"巴哈姆特", "木棉花", "Ani-One", "Viu", "myTV SUPER"},
}
TAG_GROUPS = {  # 标签 7 类，值为命中数
    "热血战斗": {"热血", "龙傲天"}, "恋爱": {"恋爱", "狗粮", "后宫"}, "异世界": {"异世界", "穿越"},
    "百合": {"百合"}, "校园": {"校园"}, "悬疑": {"悬疑"}, "国产": {"国产"},
}
MONO = ("drive", "bili_yr", "pixiv_yr")
W = (0.3, 0.7)   # 融合权重：HistGBDT / ExtraTrees


def _lst(s):
    try:
        return [x.strip() for x in json.loads(s or "[]") if x.strip()]
    except (TypeError, ValueError):
        return []


def features(df):
    """方案A（2026-10-14）：18 个特征。"""
    sm, tg = df.streaming.map(_lst), df.tags.map(_lst)
    X = pd.DataFrame({
        "drive": df.anime_drive.map(DRIVE),
        "mal_score": df.mal_score.fillna(df.mal_score.median()),
        "bili": np.log1p(df.bili_heat.fillna(0)), "pixiv": np.log1p(df.pixiv_illusts.fillna(0)),
    }, index=df.index)
    X["sm_prime"] = sm.map(lambda l: int("Amazon Prime Video" in l))
    X["sm_cnt"] = sm.map(len)
    for k, group in SM_GROUPS.items():
        X["sm_" + k] = sm.map(lambda l, g=group: len(set(l) & g))
    for k, group in TAG_GROUPS.items():
        X["tg_" + k] = tg.map(lambda l, g=group: len(set(l) & g))
    X["tg_cnt"] = tg.map(len)
    yr = df.sd.dt.year
    for c in HEAT:
        X[c + "_yr"] = X[c].groupby(yr).rank(pct=True)
    return X.drop(columns=list(HEAT))


def make_model(cols):
    from sklearn.ensemble import ExtraTreesClassifier, HistGradientBoostingClassifier

    class Avg:
        def __init__(self):
            self.ms = [
                HistGradientBoostingClassifier(max_depth=3, max_features=0.3, learning_rate=0.05, max_iter=200,
                                               min_samples_leaf=20, l2_regularization=1.0, random_state=0,
                                               monotonic_cst=[1 if c in MONO else 0 for c in cols]),
                ExtraTreesClassifier(500, min_samples_leaf=5, max_features=0.5, n_jobs=-1, random_state=0),
            ]

        def fit(self, X, y):
            for m in self.ms:
                m.fit(X, y)
            return self

        def predict(self, X):
            return sum(w * m.predict_proba(X)[:, 1] for w, m in zip(W, self.ms))

    return Avg()


def main():
    warnings.filterwarnings("ignore")
    from sklearn.metrics import brier_score_loss, roc_auc_score
    from sklearn.model_selection import RepeatedStratifiedKFold

    today = pd.Timestamp(timeutil.today())
    cut = today - pd.Timedelta(days=WIN)
    with open_v2(DB, readonly=True) as con:
        df = training_frame(con, today)
    df["sd"] = pd.to_datetime(df.start_date, errors="coerce")
    df["ad"] = pd.to_datetime(df.s2_announce_date, errors="coerce")
    ex = df.status.isin(["excluded", "completed"]).to_numpy()   # 不进训练/评估：excluded 与 completed（没宣布但已完结）
    trm = (df.sd <= cut).to_numpy() & ~ex
    X = features(df)
    cols = list(X.columns)
    y = df.ad.notna().astype(int).to_numpy()  # 宣布即算续作（不限窗口）
    Xt, yt = X[trm], y[trm]

    reps = 5
    oof = np.zeros(trm.sum())
    for tr, te in RepeatedStratifiedKFold(n_splits=5, n_repeats=reps, random_state=0).split(Xt, yt):
        oof[te] += make_model(cols).fit(Xt.iloc[tr], yt[tr]).predict(Xt.iloc[te]) / reps
    full = make_model(cols).fit(Xt, yt)
    p_all = full.predict(X)
    p_all[trm] = oof

    # 评估两项：① 全部可训练番的折外 AUC；② 两年 AUC：标签 = 完结+730 天内已宣布，只算已过该点的番，
    #   分数 = oof × F(完结+730)（时间曲线到那天的累计比例，s2 = 1 − F）
    from ..inference import build as Bd, shape as Mo
    ed = pd.to_datetime(df.end_date, errors="coerce").fillna(df.sd)
    eday = ((ed - df.sd).dt.days.clip(lower=0) + WIN).to_numpy()
    tpt = df.sd + pd.to_timedelta(eday, "D")
    curve = Mo.load(Bd.MODEL_PATH)
    fr = Bd.frame(Bd.load_train_rows(DB))
    Lmap = {int(m): float(l) for m, l in zip(fr.mal_id, fr.L)}
    s2 = np.array([1.0 - curve.cdf_at([Lmap[int(m)]], [d - 0.5])[0, 0] if pd.notna(m) and int(m) in Lmap else np.nan
                   for m, d in zip(df.mal_id, eday)])[trm]
    y2 = (df.ad <= tpt).to_numpy()[trm]
    ok2 = (tpt <= today).to_numpy()[trm] & ~np.isnan(s2)
    drv = pd.DataFrame({"d": df.anime_drive[trm].values, "y": yt, "p": oof}).groupby("d").mean().round(3)
    metrics = {
        "n_train": int(trm.sum()), "pos": int(yt.sum()), "n_feat": len(cols),
        "auc_all": round(float(roc_auc_score(yt, oof)), 4),
        "brier_all": round(float(brier_score_loss(yt, oof)), 4),
        "tp2y_n": int(ok2.sum()), "tp2y_pos": int(y2[ok2].sum()),
        "auc_tp2y": round(float(roc_auc_score(y2[ok2], (oof * (1 - s2))[ok2])), 4),
        "drive_calib": drv.to_dict("index"),
    }
    p2, src = {}, {}
    for mal, p, t in zip(df.mal_id, p_all, trm):
        if pd.isna(mal) or int(mal) in p2:
            continue
        p2[int(mal)] = float(p)
        src[int(mal)] = "oof" if t else "fit"
    pkg = {"kind": "seq", "name": MODEL_NAME, "win": WIN, "cut": str(cut.date()), "trained_at": str(today.date()),
           "p2": p2, "src": src, "cols": cols, "metrics": metrics}
    tmp = ensure_parent(OUT) + ".tmp"
    with open(tmp, "wb") as fh:
        pickle.dump(pkg, fh, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp, OUT)
    with open(OUT_MODELS, "wb") as fh:
        pickle.dump({"models": full.ms, "avg": "weighted", "weights": list(W), "cols": cols, "cut": str(cut.date())}, fh, protocol=pickle.HIGHEST_PROTOCOL)
    print(json.dumps(metrics, ensure_ascii=False))
    print(f"写入 {OUT}：{len(p2)} 部（交叉预测 {sum(v == 'oof' for v in src.values())}）")


if __name__ == "__main__":
    main()
