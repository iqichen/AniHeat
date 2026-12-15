"""同分取升序中位秩，保留输入顺序。"""

from collections import Counter


def compute_season_percentiles(scores: list[int]) -> list[float]:
    n = len(scores)
    if n <= 1:
        return [1.0] * n
    below = 0
    by_score = {}
    for score, count in sorted(Counter(scores).items()):
        by_score[score] = (below + (count - 1) / 2) / (n - 1)
        below += count
    return [by_score[score] for score in scores]
