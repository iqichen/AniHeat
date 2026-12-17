"""搜索词规范、目录勾选和站点配置。"""
import re

# 从标题里剥掉的季数、part、剧场版、前后篇。
ANIME_AFFIX_RE = re.compile(
    r"(?:"
    r"新剧场版|剧场版"
    r"|第\s*[0-9一二三四五六七八九十]+\s*(?:期|季|部分|部|クール)"
    r"|(?<![a-z])\d+\s*(?:st|nd|rd|th)?\s*season(?![a-z])"
    r"|(?<![a-z])season\s*\d+"
    r"|(?<![a-z])part\.?\s*\d+"
    r"|[前后]\s*篇"
    r")",
    flags=re.IGNORECASE,
)

# Bangumi 默认勾选。当季全部番（电视动画和剧场版）放在一起。
# 百分位 = 评分人数严格更少的番占比。没有开播日的不勾，低于线的仍可手选。
# 往季：达到 COUNT_RATING_PERCENTILE 才勾。分数达到 COUNT_RATING_SCORE_MIN 的放到 COUNT_RATING_SCORE_PERCENTILE。
# 一周新番（当前季）：达到 COUNT_RATING_CURRENT_PERCENTILE 就勾，不看分数。
# 有开播日的不足 COUNT_RATING_MIN 部时，按评分人数从高到低补到这个数。已经多过的不减。
COUNT_RATING_PERCENTILE = 60
COUNT_RATING_SCORE_MIN = 7
COUNT_RATING_SCORE_PERCENTILE = 40
COUNT_RATING_CURRENT_PERCENTILE = 30
COUNT_RATING_MIN = 20

# 页面徽章文案。
BAN_LABEL_TAKEDOWN = "视频下架"   # ban_takedown：搜得到，热度偏低
BAN_LABEL_BLOCKED = "搜索词屏蔽"  # ban_blocked：搜索词被挡，基本搜不到

ALERT_DEDUPE_SEC = 30 * 60
RANK_OPEN_FROM_YEAR = 2016
SEASON_ANCHORS = (1, 4, 7, 10)
