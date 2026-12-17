"""续作概率模型版本名：唯一定义处（legacy_seq 输出文件名、build 读取路径、接口展示都从这里来）。

命名：{版本号}{模型名}_f{特征数}_{AUC×1000}_{两年AUC×1000}_{日期中位误差}d，新版本只改 MODEL_NAME。
日期中位误差 = 预测两次（完结后 30 天未宣布改猜条件中位日）的中位绝对误差，单位天，一位小数。
"""
import re

MODEL_NAME = "2.4kizashi_v24_final15_cat_f15_904_2026-12-16"


def model_info(name: str = MODEL_NAME) -> dict:
    """兼容 2.5sequelle、2.0kizashi 及 2.0kizashi_cure_* 模型名。"""
    m = re.fullmatch(r"(\d+\.\d)([a-z]+)_f(\d+)_(\d{3}|1000)_(\d{3}|1000)(?:_(\d+(?:\.\d+)?)d)?", name)
    if m:
        return {"name": m[2].capitalize(), "version": m[1], "features": int(m[3]),
                "auc": int(m[4]) / 1000, "auc_2y": int(m[5]) / 1000,
                "date_err_days": float(m[6]) if m[6] else None, "file": name}
    m2 = re.fullmatch(r"(\d+\.\d)([a-z]+)_([A-Za-z0-9_]+)_f(\d+)_(\d{3}|1000)_(\d{4}-\d{2}-\d{2})", name)
    if m2:
        return {"name": m2[2].capitalize(), "version": m2[1], "arch": m2[3],
                "features": int(m2[4]), "auc": int(m2[5]) / 1000,
                "auc_2y": None, "date_err_days": None, "trained_at": m2[6], "file": name}
    return {"name": name, "file": name}
