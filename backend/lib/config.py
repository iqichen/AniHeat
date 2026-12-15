"""参数。只放常量，不放逻辑；手工名单在 data/settled.json（不常改）和 data/tuning.json（常改）。"""
from __future__ import annotations

import re

# ==============================================================================
# 搜索、热度、名额（手工名单见 data/settled.json、data/tuning.json）。
# ==============================================================================

# 共用禁用池等在 data/settled.json（不常改）；屏蔽词（alias_blocklist）、灰名单/系数（name_rules）在 data/tuning.json（常改）。lib/manual_lists.py 分开读。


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

# 页面徽章文案。海报、勾选列表、续作曲线都读这两个，改这里就全变。
BAN_LABEL_TAKEDOWN = "视频下架"   # ban_takedown：搜得到，热度偏低
BAN_LABEL_BLOCKED = "搜索词屏蔽"  # ban_blocked：搜索词被挡，基本搜不到

# B站搜索：限速在每个出口节点上（backend/lib/node_pool.py，单节点约每秒 1.5 次，再快会连续返回空包）。
# 一轮最多同时发几个请求：至少 3，节点多时按节点数放大，封顶 SEARCH_CONCURRENCY_MAX。
SEARCH_CONCURRENCY = 3
SEARCH_CONCURRENCY_MAX = 12
PAGE_HEAT_GAIN_STOP = 0.03      # 本页新增热度占累计热度低于它就停
# 番剧精排只翻胜出词这么多页。其他搜索词用初筛第一页，不再往下翻。
ANIME_SEARCH_PAGES = 6
CHAR_SEARCH_PAGES = 5             # 官名、手动别名都翻这么多页
# 挖到的别名，按这个顺序。每一项是 (翻页, 权重)，有几项就最多搜几个。手动别名不在这里，全部另搜。
MINED_ALIASES = ((3, 0.9), (2, 0.6))

# 热度：单条爆款先封顶到前 HEAT_SUM_MAX 条合计的 HEAT_VIRAL_CAP_RATIO，再取前 HEAT_SUM_MAX 条相加。
HEAT_SUM_MAX = 200                # 热度 = 前这么多条视频热度直接相加
# 单条视频热度 = 等效播放：播放、点赞+1.25收藏、弹幕/√时长+1.67评论 三项按目标占比加权
HEAT_SHARE = (0.4, 0.3, 0.3)       # 播放 / 点赞收藏 / 弹幕评论 的目标占比（无数据标定）
HEAT_FAV_WEIGHT = 1.25            # 点赞收藏 = 点赞 + 它 × 收藏（收藏比点赞更难得，经验值）
HEAT_REPLY_WEIGHT = 1.67          # 弹幕评论 = 弹幕/√分钟 + 它 × 评论（经验值）
HEAT_MIN_DURATION = 0.1           # 时长（分钟）下限，防止 √时长 除零
HEAT_DURATION_FALLBACK = 1.0      # 时长解析不了时按这么多分钟算
HEAT_APPROVAL_PER_VIEW = 0.0686   # 全体视频 (点赞+1.25收藏)/播放，2026-07 数据
HEAT_INTERACT_PER_VIEW = 0.00564  # 全体视频 (弹幕/√分钟+1.67评论)/播放
HEAT_SHORT_MIN = 0.5              # 短于这么多分钟的视频降权
HEAT_VIRAL_CAP_RATIO = 0.25       # 单条视频最多占前 HEAT_SUM_MAX 条合计的这个比例
HEAT_VIRAL_CAP_ROUNDS = 8         # 爆款封顶最多迭代几轮（封顶后第二名可能又超，依次压）
CHAR_MIN_VIDEOS = 5               # 角色有效视频少于这么多条不上榜
CURRENT_WINDOW_MIN_DAYS = 30      # 当季热度时间窗 = [开播日, 今天]，不足这么多天（含未开播）就从今天往前补满
ALIAS_WEIGHT_OFFICIAL = 1.0     # 官名和手动别名。手动别名只是搜索要加胜出词
SIBLING_DECAY_MAX = 0.5          # 同框衰减最多压掉的比例（n ≥ SIBLING_FULL_N 时系数 1 − 它）
SIBLING_FULL_N = 6               # 同框衰减：先慢后快，w = 1 - 0.5*(n/6)^2，6 人及以上 0.5（1 人 0.99、2 人 0.94、3 人 0.875、4 人 0.78、5 人 0.65）
# 在这么多部番的首页都出现的 tag 算泛用词，不当角色别名。
ALIAS_GENERIC_ANIME_MIN = 3
# 挖别名（从带官名的视频里数 tag）。和手动别名相同的跳过，从后面的够格 tag 里补。
DEEP_TAG_MIN_COUNT = 4            # 至少出现几条视频
DEEP_TAG_MIN_SHARE = 0.05         # 至少占带官名视频的比例
TAG_HAN_MAX = 5                   # 挖到的 tag 里汉字和假名合计最多这么多，多了丢掉
TAG_LATIN_MAX = 10                # 英文字母最多这么多。数字和标点不计数

# 番剧系数
ANIME_TITLE_ONLY_COEF = 0.85       # 只有标题含番名
ANIME_SINGLE_CHAR_COEF = 0.6      # 无番名、只命中 1 个 3 字以上主角
ANIME_SINGLE_SHORT_CHAR_COEF = 0.4  # 无番名、只命中 1 个 2 字主角
ANIME_MULTI_CHAR_COEF = 0.85       # 无番名、命中 ≥2 个角色
ANIME_TAG_COEF = 1.0               # tag 里有番名或别名（标题有番名且命中 ≥2 个角色也是它）
ANIME_COEF_MIN = 0.5               # 番剧视频系数低于它的不算（即只有 1 个 2 字主角的 0.4 不计入番剧热度）
MAIN_CHAR_SUBSTR_MIN_LEN = 4       # 番剧系数里主角名这么多字以上，tag 包含即算；更短要 tag 整词相等
ANIME_LONG_CHAR_MIN_LEN = 3        # 只命中 1 个主角时，这么多字以上按 ANIME_SINGLE_CHAR_COEF，更短按 SHORT

# 风险报告「提醒」栏
ANIME_ALIAS_CAND_MIN = 8          # 番名首页至少出现几次的 tag 才列为别名候选
ALIAS_ADD_SHARE = 0.10            # 挖到的别名占这部番 / 这个角色至少这么多，才建议写进库
ALIAS_TRIM_SHARE = 0.05           # 角色手动别名占比低于这个，建议从库里拿掉
ALIAS_ANIME_TRIM_SHARE = 0.10     # 番剧别名贡献热度占比低于这个，建议从库里拿掉
REPORT_CLASH_MIN_HITS = 50        # 热度报告「同番撞名」只列合计出现 ≥ 这个次数的词，少的不显示
REPORT_FRAGMENT_MIN_HITS = 20  # 热度报告「同ip角色简称」只列合计出现 ≥ 这个的词（格式同「同番撞名」）
ALIAS_SEASON_PERCENTILE = 90      # 从热到冷排，第 90% 那个精排角色的热度。别名达到这条线才过，不是比过 90% 的角色
ANIME_ALIAS_CAND_TOP = 3          # 每部番最多列几个

# 名额。
DEEP_ANIME_COUNT = 15
RESTRICTED_TOP_N = 5              # 受限番剧（见 rank/restricted_anime.py）：初筛进当季前几才上番剧榜、角色正常排；否则名下角色只留角色榜（男女分开）前几
DASHBOARD_RANK_COUNT = 15
RANK_COOLDOWN_SEC = 30 * 60     # 同一季两轮实时计算的最短间隔（每季各算各的，从这一季上一轮开跑算起，取消或被拦截也算；站长设备不受限）
RANK_SLOW_ALERT_SEC = 20 * 60     # 一轮算了这么久还没完就提醒（每轮只提醒一次）
ALERT_DEDUPE_SEC = 30 * 60        # 同一种提醒这么久内只发一次

# 新番档：1/4/7/10 月。
SEASON_ANCHORS = (1, 4, 7, 10)
SEASON_OPTION_YEARS = range(2016, 2028)
# 防爬虫：只限「能逐条扫」的接口（续作详情、季度目录、帖子翻页、发帖点赞、开排行）。
# 先允许这么多次连发（点开、翻页、换季都算在里面），之后平均隔 API_CRAWL_INTERVAL 秒一条。
API_CRAWL_BURST = 40
API_CRAWL_INTERVAL = 0.5
# /api/heat 会请求 B站。连着点开几部番用突发；之后每秒最多一条，避免一个 IP 把查询队列占满。
API_HEAT_BURST = 12
API_HEAT_INTERVAL = 1.0
RANK_OPEN_FROM_YEAR = 2016   # 往季下拉框从 2016年1月起。更早的季度不开放（例如 2015-04 银魂°）
HISTORY_DAYS = 120   # 只给库外单番热度的上限；库内按 IP 从首播算到现在，不封顶。季榜往季窗见 bili.anime_search_window
# 库外单番热度：这天及以后开播的只算开播日起 HISTORY_DAYS 天，更早的算到现在。库内 IP 热度不用这条。
HEAT_WINDOW_FROM = "2025-01-01"
# 时间衰减（当前季度）：系数 = DECAY_HEAT_BASE/(发布天数+K) × 0.5^(发布天数/半衰期)。
DECAY_DAY_OFFSET = 4.0
HISTORY_HEAT_BASE = 5.0          # 往季热度底数：不衰减，单条热度直接乘它
DECAY_HEAT_BASE = 110.0          # 热度底数：当前季度单条热度 = 底数/(天数+4) × 半衰期衰减
DECAY_HALF_LIFE_DAYS = 40.0

# 站名和网址：榜单图（poster.py）用这里；前端用 frontend/src/lib/site.ts，两边要一致
SITE_NAME = "番剧数研所"
SITE_URL = "https://aniheat.dev"
