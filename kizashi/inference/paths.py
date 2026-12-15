# -*- coding: utf-8 -*-
"""播出期间特征权重 w 的路径（播出期展示效果）。

播出期间用伪随机台阶（每周一档，超出额度换种子重抽）和每日起伏，
再叠「日热·中」：周台阶高度按伪热度拉长/压矮，日起伏略加大，做出天天有统计的手感。
种子是 crc32(mal_id|首播序数+天|用途)，同一部同一天每次都一样。最后一周用小起伏走到完结日的 1。
起伏最后收窄到 NARROW 倍（相对直线进度），不截顶。
完结之后 w 固定为 1，没有完结后的起伏，这一段不在这里算。

这里只算到完结日。
"""
from __future__ import annotations

import math
import zlib

import numpy as np

# 日起伏，以及按伪热度拉长或压矮周台阶。
LOCAL_SD = 0.10
HEAT_AMP = 0.30
PERSIST = 0.72
# 台阶和每日起伏相对直线进度（第 t 天 = t/L）只留这个比例，不封顶。
NARROW = 0.35
# 大幅加上、小幅加上、停住、反向。每周落到其中一档。
TIERS = (1.0, 0.45, 0.0, -0.35)


def unit_draw(mal, ordinal, tag=""):
    """(0, 1) 上的固定数。同一部、同一天、同一用途，每次都是这个数。"""
    return (zlib.crc32(f"{mal}|{ordinal}|{tag}".encode()) + 0.5) / 4294967296.0


def _tier(mal, origin, day):
    d = unit_draw(mal, origin + day, "tier")
    return TIERS[min(int(d * 4), 3)]


def stair_step(mal, origin, day):
    prev = 0.0 if day <= 7 else _tier(mal, origin, day - 7)
    return float(_tier(mal, origin, day) - prev)


def _heat_scale(mal, origin, day, length, amp=HEAT_AMP):
    """伪热度：开播偏高、中段有峰，周间确定性噪声；用来拉长/压矮当周台阶。"""
    p = min(max(day / max(float(length), 1.0), 0.0), 1.0)
    env = 1.0 + amp * (0.55 * math.exp(-2.2 * p) + 0.35 * math.sin(math.pi * p) - 0.20)
    noise = 1.0 + amp * 0.65 * (2.0 * unit_draw(mal, origin + day, "heat") - 1.0)
    return max(0.25, min(2.2, env * noise))


def _cap_scale_arr(days, length):
    """额度：前半段是 1，过半后按半衰期下降，完结前一周降到 0.1。"""
    target = max(length - 7.0, 0.0)
    start = min(0.5 * length, target)
    out = np.ones_like(days)
    span = target - start
    late = days > start
    if span < 1.0:
        out[late] = 0.1
        return out
    hl = span * math.log(2.0) / math.log(10.0)
    out[late] = np.exp(-(days[late] - start) * math.log(2.0) / hl)
    return out


def _bands(n, length, ef, ea, gap):
    days = np.arange(n, dtype=np.float64)
    done = np.minimum(days / length, 1.0)
    chord = 1.0 / (1.0 + np.exp(-(ef + done * ea)))
    half = _cap_scale_arr(days, length) * gap
    lo = np.clip(chord - half, 1e-4, 1 - 1e-4)
    hi = np.clip(np.maximum(chord + half, lo), 1e-4, 1 - 1e-4)

    def lg(p):
        return np.log(p / (1 - p))

    a = (lg(lo) - ef) / ea
    b = (lg(hi) - ef) / ea
    return np.minimum(a, b) - 1e-8, np.maximum(a, b) + 1e-8


class _Band:
    def __init__(self, n, length, ef, ea, gap):
        self.lo, self.hi = _bands(n, length, ef, ea, gap)

    def ok(self, level, d):
        return self.lo[d] <= level <= self.hi[d]

    def fits(self, level, a, b):  # 天 a..b（含）
        return self.lo[a:b + 1].max() <= level <= self.hi[a:b + 1].min()

    def miss(self, level, a, b):
        return max(float((self.lo[a:b + 1] + 1e-8 - level).max()),
                   float((level - self.hi[a:b + 1] + 1e-8).max()), 0.0)


def _redraw(band, mal_base, origin, breach, level_before, a, b, length):
    """超限日 A 先试 mal+A，还超就 mal+2A、mal+3A，直到这几天都回到额度里。"""
    best_mal, best_level, best_miss = mal_base + breach, level_before, None
    hs = _heat_scale(mal_base, origin, breach, length)
    for k in range(1, 401):
        trial = mal_base + k * breach
        new_level = level_before + stair_step(trial, origin, breach) * hs
        if band.fits(new_level, a, b):
            return trial, new_level
        m = band.miss(new_level, a, b)
        if best_miss is None or m < best_miss:
            best_miss, best_mal, best_level = m, trial, new_level
    return best_mal, best_level


def _shelf(n_days, mal, origin, length, ef, ea):
    """每周一档的台阶（标价），天 0..n_days-1。n_days 要覆盖到完结日。"""
    shelf = np.zeros(n_days)
    length = max(float(length), 1.0)
    last = min(int(math.floor(length)), n_days - 1)
    anchor = max(last - 7, 0)
    u0 = 1 / (1 + math.exp(-ef))
    u1 = 1 / (1 + math.exp(-(ef + ea)))
    gap = abs(u1 - u0)
    if abs(ea) < 1e-8 or gap < 1e-4:
        shelf[:last + 1] = np.minimum(np.arange(last + 1) / length, 1.0)
        shelf[last] = 1.0
        return shelf
    band = _Band(anchor + 1, length, ef, ea, gap)
    path = np.zeros(anchor + 1)
    level, prev_air, mal_base = 0.0, 0, int(mal)
    for day in range(7, anchor, 7):
        spins = 0
        while prev_air > 0 and spins < 12:
            spins += 1
            breach = next((d for d in range(prev_air + 1, day) if not band.ok(level, d)), None)
            if breach is None:
                break
            before = float(path[prev_air - 1])
            mal_base, level = _redraw(band, mal_base, origin, breach, before, prev_air, breach, length)
            path[prev_air:day] = level
            if not band.fits(level, prev_air, breach):
                break
        new_level = level + stair_step(mal_base, origin, day) * _heat_scale(mal_base, origin, day, length)
        if not band.ok(new_level, day):
            mal_base, new_level = _redraw(band, mal_base, origin, day, level, day, day, length)
        path[prev_air + 1:day] = level
        path[day] = new_level
        level, prev_air = new_level, day
    breach = next((d for d in range(prev_air + 1, anchor + 1) if not band.ok(level, d)), None)
    if breach is not None and prev_air > 0:
        before = float(path[prev_air - 1])
        mal_base, level = _redraw(band, mal_base, origin, breach, before, prev_air, anchor, length)
    if prev_air < anchor:
        path[prev_air + 1:anchor + 1] = level
    shelf[:anchor + 1] = path
    if anchor < last:
        shelf[anchor + 1:last + 1] = level
    return shelf


def _with_local(shelf, mal, origin, length):
    """台阶上加每日起伏（调价日清零），最后一周单独走到完结日的 1。只算到完结日。"""
    n = shelf.size
    last = min(int(math.floor(length)), n - 1)
    anchor = max(last - 7, 0)
    sh = shelf.tolist()
    o = list(sh)
    z = 0.0
    o[anchor] = sh[anchor]
    for day in range(1, anchor + 1):
        if abs(sh[day] - sh[day - 1]) > 1e-8:
            z = 0.0
        else:
            z = PERSIST * z + LOCAL_SD * (2.0 * unit_draw(mal, origin + day, "day") - 1.0)
        o[day] = sh[day] + z
    o[anchor] = sh[anchor]
    if last <= anchor:
        o[last] = 1.0
    else:
        s2 = 0.040 ** 2
        prev = o[anchor]
        pt = float(anchor)
        for day in range(anchor + 1, last + 1):
            remain = last - pt
            step = day - pt
            mean = prev + (1.0 - prev) * step / remain
            var = s2 * step * max(last - day, 0.0) / remain
            if var <= 1e-16:
                prev = mean
            else:
                prev = mean + (2.0 * unit_draw(mal, origin + day, "last") - 1.0) * math.sqrt(var * 3.0)
            pt = float(day)
            o[day] = prev
        o[last] = 1.0
    return np.array(o[:last + 1])


def airing_weight(mal, origin, length, ef, ea):
    """播出期间的 w，天 0..floor(L)，最后一天是 1。之后的天数 w 都是 1。

    mal 是 mal_id，origin 是首播日的序数（date.toordinal），length 是播出天数 L。
    """
    length = float(length)
    n_days = int(math.floor(max(length, 1.0))) + 1
    shelf = _shelf(n_days, int(mal), int(origin), length, float(ef), float(ea))
    w = _with_local(shelf, int(mal), int(origin), length)
    done = np.arange(w.size) / max(w.size - 1, 1)
    return done + NARROW * (w - done)


def airing_weights(jobs):
    """多进程用：jobs 是 (mal, origin, length, ef, ea) 的列表。"""
    return [airing_weight(*job) for job in jobs]
