# -*- coding: utf-8 -*-
"""续作宣布时间分布，参数保存在 kizashi/weights/shape.pkl。

固定曲线 theta = (q 的 logit, delta, log sig_n, mu, log sig)。
条件曲线另有两个系数，以每部番的 z 调整 q 的 logit。
  F(t) = q · 完结 bump（以完结日 L+delta 为中心、sig_n 宽的正态，截在开播日之后）
       + (1−q) · 对数正态（开播后第 t 天，中位数 e^mu 天，sig）。
曲线只决定「时间」，高低只由续作模型的 p 决定（见 build.py）。
"""
from __future__ import annotations

import pickle
from typing import NamedTuple

import numpy as np
from scipy.stats import norm


class Tail(NamedTuple):
    """超过完结后两年的概率质量，以及超出部分的指数均值。"""
    late_share: float
    late_mean_days: float


# 仅供没有长尾字段的旧模型及无法识别尾部的训练折使用。
LEGACY_TAIL = Tail(29 / 249, 540.0)


def shape_cdf(theta, L, t):
    """假如有续作，宣布在开播后 t 天之前的比例。L、t 按 numpy 广播。"""
    th = theta
    q = 1 / (1 + np.exp(-th[0])); d, sn, mu, sg = th[1], np.exp(th[2]), th[3], np.exp(th[4])
    L = np.asarray(L, np.float64); t = np.asarray(t, np.float64)
    c = L + d; z0 = norm.cdf(-c / sn)
    fn = np.clip((norm.cdf((t - c) / sn) - z0) / (1 - z0), 0, 1)
    fl = norm.cdf((np.log(np.maximum(t, 1e-6)) - mu) / sg)
    return q * fn + (1 - q) * fl


class Curve:
    """u0 是训练时 p 的中位数，用于续作概率表里没有的番。"""

    def __init__(self, theta, u0, kind="fixed", *, late_share=LEGACY_TAIL.late_share,
                 late_mean_days=LEGACY_TAIL.late_mean_days):
        self.kind = kind
        self.theta = np.asarray(theta, np.float64)
        size = {"fixed": 5, "conditional": 7}.get(kind)
        if size is None or self.theta.shape != (size,):
            raise ValueError(f"shape.pkl 参数不匹配：kind={kind}, theta.shape={self.theta.shape}")
        self.u0 = float(u0)
        self.late_share = float(late_share)
        self.late_mean_days = float(late_mean_days)
        if not (0 <= self.late_share <= 1 and 0 < self.late_mean_days < np.inf):
            raise ValueError("shape.pkl 长尾参数无效")

    def cdf_at(self, L, t, z=None):
        """每行一部番（L），每列一个时间点 t。"""
        L = np.atleast_1d(np.asarray(L, np.float64))
        t = np.atleast_1d(np.asarray(t, np.float64))
        theta = self.theta[:5]
        if self.kind == "conditional" and z is not None:
            z = np.atleast_2d(np.asarray(z, np.float64))
            if z.shape != (len(L), 2):
                raise ValueError("每部番需要两个时间曲线特征")
            logit = theta[0] + z @ self.theta[5:]
            theta = (logit[:, None], *theta[1:])
        return shape_cdf(theta, L[:, None], t[None, :])


FixedCurve = Curve


def load(path):
    """读取五参数固定曲线或七参数条件曲线。"""
    with open(path, "rb") as fh:
        pkg = pickle.load(fh)
    return Curve(pkg["theta"], pkg["u0"], kind=pkg.get("kind", "fixed"),
                 late_share=pkg.get("late_share", LEGACY_TAIL.late_share),
                 late_mean_days=pkg.get("late_mean_days", LEGACY_TAIL.late_mean_days))
