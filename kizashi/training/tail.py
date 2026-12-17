"""从训练折内已满两年的作品估计长尾，截止日之后的官宣一律视为右删失。"""
from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

from ..inference.build import SEQ_WIN
from ..inference.shape import LEGACY_TAIL, Tail


def estimate_tail(df, cutoff) -> Tail:
    """以完结后第 730 天为界，分母包含成熟队列中所有最终会官宣的作品。

    在该日仍未官宣者中，比例 q 日后会官宣，超期服从指数分布，其余永不官宣。
    右删失于 x 天者的似然为 1-q+q*exp(-x/mean)。EM 按后验概率计入其
    在险天数，避免把所有未官宣者当负例，或假定它们最终都会官宣。
    """
    cutoff = pd.Timestamp(cutoff)
    boundary = df.ed + pd.Timedelta(days=SEQ_WIN)
    mature = (df.sd <= df.ed) & (boundary <= cutoff)
    event = df.ad <= cutoff
    early = int((mature & event & (df.ad <= boundary)).sum())
    late = (df.ad - boundary).dt.days[mature & event & (df.ad > boundary)].to_numpy(float)
    censored = (cutoff - boundary).dt.days[mature & ~event].to_numpy(float)
    if not len(late) or not early:
        return LEGACY_TAIL

    at_risk = len(late) + len(censored)
    q, mean = len(late) / at_risk, late.mean()
    for _ in range(2000):
        surviving = q * np.exp(-censored / mean)
        weights = surviving / (1 - q + surviving)
        expected = len(late) + weights.sum()
        new_q = expected / at_risk
        new_mean = (late.sum() + weights @ censored) / len(late)
        if abs(new_q - q) < 1e-10 and abs(new_mean - mean) < 1e-8 * mean:
            return Tail(float(expected / (early + expected)), float(new_mean))
        q, mean = new_q, new_mean
    warnings.warn("长尾估计未收敛，使用旧模型默认值", RuntimeWarning)
    return LEGACY_TAIL
