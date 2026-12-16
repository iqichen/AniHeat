"""Future announcement probabilities from the same survival array as the daily curve."""
from datetime import timedelta

import numpy as np


def forecast(today, survival, p_remain):
    # S[0] 是今日收盘，(0, 30] 是明日起的 30 个日历日。
    scale = p_remain / survival[0] if survival[0] else 0.0
    mass = np.clip((survival[:-30] - survival[30:]) * scale, 0, 1)
    best = int(np.argmax(mass))
    return dict(p_remain=float(p_remain), p_next_30=float(mass[0]),
                p_next_90=float(np.clip((survival[0] - survival[90]) * scale, 0, 1)),
                window_start=(today + timedelta(days=best + 1)).isoformat(),
                window_end=(today + timedelta(days=best + 30)).isoformat(),
                window_prob=float(mass[best]))
