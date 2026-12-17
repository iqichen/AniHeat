"""续作概率模型版本名：唯一定义处（legacy_seq 输出文件名、build 读取路径、接口展示都从这里来）。

命名：{版本号}{模型名}_f{特征数}_{AUC×1000}_{两年AUC×1000}_{日期中位误差}d，新版本只改 MODEL_NAME。
日期中位误差 = 预测两次（完结后 30 天未宣布改猜条件中位日）的中位绝对误差，单位天，一位小数。
"""
import functools
import pickle
import re
from pathlib import Path

MODEL_NAME = "2.4kizashi_v24_final15_cat_f15_904_2026-12-16"
_WEIGHTS_DIR = Path(__file__).resolve().parent / "weights"


def _round(value, ndigits=4):
    return round(float(value), ndigits) if value is not None else None


@functools.lru_cache(maxsize=8)
def _load_weight_summary(name: str) -> dict:
    """从权重包与 shape.pkl 读取已验证指标，供 /api/meta 与 /api/curve/model 直接展示。"""
    summary = {}
    pkg_path = _WEIGHTS_DIR / f"{name}.pkl"
    if pkg_path.exists():
        try:
            with pkg_path.open("rb") as f:
                pkg = pickle.load(f)
            m = pkg.get("metrics") or {}
            if m:
                summary["metrics"] = {
                    "auc": _round(m.get("auc")),
                    "brier": _round(m.get("brier")),
                    "logloss": _round(m.get("logloss")),
                    "ece10": _round(m.get("ece10")),
                    "n_train": m.get("n_train"),
                    "n_oof": m.get("n_oof"),
                    "pos": m.get("pos"),
                    "n_feat": m.get("n_feat"),
                    "score": _round(m.get("score"), 5),
                    "time23_auc": _round(m.get("time23_auc")),
                    "time23_logloss": _round(m.get("time23_logloss")),
                    "time23_ece10": _round(m.get("time23_ece10")),
                    "recent25_auc": _round(m.get("recent25_auc")),
                    "recent25_ece10": _round(m.get("recent25_ece10")),
                }
                highlights = {}
                for k in (
                    "top50_precision", "top50_hits", "top50_lift",
                    "top100_precision", "top100_hits", "top100_lift",
                    "high_conf_threshold", "high_conf_hit_rate", "high_conf_hits", "high_conf_n",
                    "low_conf_threshold", "low_conf_reject_rate", "low_conf_correct", "low_conf_n",
                ):
                    if k in m and m[k] is not None:
                        highlights[k] = _round(m[k], 4) if isinstance(m[k], float) else m[k]
                if highlights:
                    summary["highlights"] = highlights
                if m.get("ensemble"):
                    summary["ensemble"] = list(m["ensemble"])
        except Exception:
            pass

    shape_path = _WEIGHTS_DIR / "shape.pkl"
    if shape_path.exists():
        try:
            with shape_path.open("rb") as f:
                sh = pickle.load(f)
            summary["survival"] = {
                "kind": sh.get("kind"),
                "u0": _round(sh.get("u0")),
                "late_share": _round(sh.get("late_share")),
                "late_mean_days": _round(sh.get("late_mean_days"), 1),
                "n": sh.get("n"),
                "trained_at": sh.get("trained_at"),
            }
        except Exception:
            pass
    return summary


def model_info(name: str = MODEL_NAME) -> dict:
    """兼容 2.5sequelle、2.0kizashi 及 2.4kizashi_* 模型名，并附带权重包中的已验证亮眼指标。"""
    m = re.fullmatch(r"(\d+\.\d)([a-z]+)_f(\d+)_(\d{3}|1000)_(\d{3}|1000)(?:_(\d+(?:\.\d+)?)d)?", name)
    if m:
        info = {"name": m[2].capitalize(), "version": m[1], "features": int(m[3]),
                "auc": int(m[4]) / 1000, "auc_2y": int(m[5]) / 1000,
                "date_err_days": float(m[6]) if m[6] else None, "file": name}
    else:
        m2 = re.fullmatch(r"(\d+\.\d)([a-z]+)_([A-Za-z0-9_]+)_f(\d+)_(\d{3}|1000)_(\d{4}-\d{2}-\d{2})", name)
        if m2:
            info = {"name": m2[2].capitalize(), "version": m2[1], "arch": m2[3],
                    "features": int(m2[4]), "auc": int(m2[5]) / 1000,
                    "auc_2y": None, "date_err_days": None, "trained_at": m2[6], "file": name}
        else:
            info = {"name": name, "file": name}

    extra = _load_weight_summary(name)
    if extra:
        # 使用权重包中的精确 4 位 AUC（如 0.9041），同时保留所有原有字段
        if "metrics" in extra and extra["metrics"].get("auc") is not None:
            info["auc"] = extra["metrics"]["auc"]
        info.update(extra)
    return info
