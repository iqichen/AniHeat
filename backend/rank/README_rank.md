# 热度排行

参数在 `backend/lib/config.py`。名单在 `data/settled.json`、`data/tuning.json`，改文件即生效，不用重启。

## 流程

`POST /api/rank` 进 `server/jobs.py`。

- 一次只跑一轮。后提交的进内存 FIFO；同季、同勾选、同常用名、同角色勾选的不重复入队。队列不落盘，重启清空。
- 同一季两轮至少隔 `RANK_COOLDOWN_SEC`（30 分钟），从这一季上一轮开跑算起，取消也算。`data/admins.json` 里的访客号不受限。`data/maint_no_cooldown.json` 里列出的季度名，下一轮不计冷却，用掉即从文件删除。
- 番剧初筛：每个搜索词按播放量搜一页，热度最高的是胜出词（`fast_term`）。取前 `DEEP_ANIME_COUNT`（15）部进精排。精排只把胜出词再翻页：当季按综合，往季按播放量，页数 `ANIME_SEARCH_PAGES`（6）。其他词留初筛那一页。
- 同 IP 合并、受限番剧前 N 在精排前就判（`rank_anime.screen_filter`）。判掉的不精排，名额由后面的候选补满。
- 打分在 `scoring.py`。同一个 IP 的番剧榜只留分数最高的一部。
- 角色：库里标了性别的主角和配角默认全部精排，不初筛。官名和手动别名都翻 `CHAR_SEARCH_PAGES`（5）页、权重 1.0；手动别名搜「胜出词 别名」，不限个数。挖到的 tag 按 `MINED_ALIASES`（3 页 0.9、2 页 0.6），和手动别名相同的跳过再补。取消勾选的这一轮不精排，仍参与同框和别名屏蔽。网页改的别名只对这一轮有效。没带 `chars` 时服务端用 `jobs.default_char_picks`：这一季每部番能上榜的角色全勾，番没勾也算。
- 结果：`cache/heat/deep_heat_{年}_{月}.json` 是公共榜（网站榜单和海报都读它）。三栏都满 `DASHBOARD_RANK_COUNT`（15）才写入；没满的另存 `cache/heat/partial/deep_heat_{年}_{月}.{jobId}.json`，用 `/api/board?jobId=`、`/api/poster?jobId=` 看。数格子在搜索词屏蔽接到榜尾之后。热度报告在 `cache/reports/热度报告_{季度}.txt`。海报按榜单时间和徽章指纹缓存，只改徽章也会重画。

从第 2 页起，本页新增热度不到累计的 `PAGE_HEAT_GAIN_STOP`（3%）就停。空包使这一轮作废。限速在每个出口节点上，约每秒 1.5 次（`node_pool`）。

`run.scope` 为 `anime` 或 `char` 时只算一边。网站提交始终是两边都算。

## 文件

- `runner.py`：主流程。
- `season.py`：季度。往季窗见下面。
- `run_state.py`：一轮的进度和状态。
- `cast.py`：角色、搜索词。角色池只读出场表里的主角/配角（`names_db.lead_cast`）。
- `rank_anime.py`：初筛、精排、同 IP 合并。
- `rank_char.py`：角色精排。
- `scoring.py`：计分。
- `names_db.py`：从 `anime.db` 读名字。
- `name_heat.py`：单番 / IP 热度。
- `heat_cache.py`：榜单文件。
- `report.py`：热度报告。
- `poster.py`：海报。
- `restricted_anime.py`：受限番剧。
- `banned_slots.py`：搜索词屏蔽的番接到榜尾。
- 翻页搜索在 `backend/lib/bili.py`。

## 计分

单条视频热度是三项等效播放，按 `HEAT_SHARE`（0.4 / 0.3 / 0.3）加权：

- 点赞收藏 = 点赞 + `HEAT_FAV_WEIGHT` × 收藏
- 弹幕评论 = 弹幕 / √分钟 + `HEAT_REPLY_WEIGHT` × 评论

短于 `HEAT_SHORT_MIN`（0.5 分钟）的视频降权。系数低于 `ANIME_COEF_MIN`（0.5）的不算进番剧热度。

时间窗（`bili.anime_search_window`，开播日 0 点，上海时间）：

- 当季：`[开播日, 今天]`。不足 `CURRENT_WINDOW_MIN_DAYS`（30，含未开播）就把起点往前推。
- 往季：开播日到同 `ip_id` 下一部有 `ip_order` 的作品开播前一天，夹在 120–720 天（`PAST_WINDOW_MIN_DAYS` / `MAX_DAYS`）。没有下一部就是 720 天。截止超过今天就截到今天，起点往前推，保证至少 120 天。角色用所属番的窗。改 `ip_order` 或开播日，下一轮开跑时清缓存后生效。

时间系数：当季 `DECAY_HEAT_BASE / (发布天数 + DECAY_DAY_OFFSET) × 0.5^(天数/DECAY_HALF_LIFE_DAYS)`。往季不衰减，乘 `HISTORY_HEAT_BASE`。

番剧视频系数（对不上为 0）：

| 情况 | 系数 |
|---|---|
| tag 里有番名或别名 | 1.0 |
| 只有标题含番名 | 0.85；同时命中至少 2 个角色则 1.0 |
| 没有番名，命中至少 2 个角色 | 0.85 |
| 没有番名，只命中 1 个至少 3 字的主角 | 0.6 |
| 没有番名，只命中 1 个 2 字主角 | 0.4 |

表里的「角色」是这部番出场表里标了性别的主角和配角，只比官名的搜索名、只看 tag，不看标题和别名：名字至少 `MAIN_CHAR_SUBSTR_MIN_LEN`（4）字时 tag 包含即算，更短要和某个 tag 整词相等。番名和别名在 tag 或标题里都按子串算。

一条视频的 tag 里有几部本季番，热度就分成几份。搜索词集合相同的只算一部（`cast.season_anime_keys`）。

角色命中：官名和别名同一条规则，出现在 tag 或标题里就算（子串即可，被包在更长的 tag 里也算），不分字数。`name_rules` 里这个 IP 的 `fragment_block`：tag 只是名字的一段、且等于其中的词，不算命中；整名和整别名不受影响。用在角色命中、同框衰减、挖 tag 时判断官名视频。

官名和手动别名权重 1.0。挖到的 tag 用 `MINED_ALIASES` 的权重。当季再乘同框衰减：`w = 1 − SIBLING_DECAY_MAX × (n/SIBLING_FULL_N)²`，往季不乘。

爆款封顶：单条最多占前 `HEAT_SUM_MAX`（200）条合计的 `HEAT_VIRAL_CAP_RATIO`（0.25），最多迭代 `HEAT_VIRAL_CAP_ROUNDS` 轮，然后取前 200 条相加。角色同样封顶。

有效视频少于 `CHAR_MIN_VIDEOS`（5）的角色不上榜。同一角色在几部下各算时，先去掉不到 5 条的，再按 `restricted_anime.pick_appearances` 选上榜的那一次。

番剧精排已经拉到、标题或 tag 对得上角色的视频，计分前补进该角色，不为此再发搜索，也不参与挖别名。只跑角色时没有这项。

没标性别的主角/配角不上榜，只参与同番屏蔽。

挖 tag：官名视频里出现至少 `DEEP_TAG_MIN_COUNT` 次且占比至少 `DEEP_TAG_MIN_SHARE`。汉字和假名合计超过 `TAG_HAN_MAX`，或英文字母超过 `TAG_LATIN_MAX`，丢掉。至少 `ALIAS_GENERIC_ANIME_MIN` 部番的首页都出现的 tag 不取。同一部番里至少 2 个角色都够格的 tag，谁都不给。另挡两类（只挡挖，不影响已有搜索）：

- 屏蔽池里角色官名和别名按分隔符切开的每一段，整词挡。自己名字切出的段仍算自己的。
- tag 清洗后至少 2 字，且是同 IP 或同一 `ban_pool_groups` 里别的角色官名的一段，丢掉。只向内包含。

搜索名和榜单名：官名在间隔号、斜杠、括号、等号、冒号处只留最前面一截；左边只剩一个字或一个字母时不切。手动别名不切。清洗后不超过 2 字的名字（含单字）自动改搜「胜出词 角色名」。

## 名单

`tuning.json`：

- `name_rules.rules`：键是 `ip.name_cn`，对该 IP 下所有番生效。`joint` 改成搜「胜出词 角色名」。`heat_scale` 按这部番所属 IP 的规则、用角色搜索名（分隔符前一截）比对，对上就乘；几条规则都对得上时用键更长的那条。`fragment_block` 见上面。
- `alias_blocklist`：挖 tag 当别名时丢掉的词。`patterns` 是正则，`exact` 整词相等才丢。手动别名不过这道。判定在 `common.invalid_alias`。
- `easter_chars`：以角色之名的彩蛋，见 `server/talk.py`。
- `ban_takedown`：视频下架，只加徽章（`BAN_LABEL_TAKEDOWN`），不改位置和热度。
- `ban_blocked`：搜索词屏蔽（`BAN_LABEL_BLOCKED`）。搜索遇到 `-111` 不当错误、不换节点重试，这个词按 0 条视频，后面的页不再请求。勾选和普通番一样。精排进了可见榜就留在原位；勾上了但没进的，接到番剧榜尾，按 Bangumi 评分人数从高到低。没勾上的不从库里补。实现在 `banned_slots.py`。

`settled.json`：

- `ban_pool_groups`：同一组里任何一部番进了当季，整组 IP 的角色官名和别名、各季番剧中文名、IP 中文名和 IP 别名都进屏蔽。只扩屏蔽，搜索名不合并。`ip.aliases` 同时是番剧搜索词，加了会改番剧热度；只想挡挖别名的词放 `alias_blocklist`。
- `bili_heat_overrides.banned`：按 `bgm_id`。这个 IP 每一季都在表里才不请求库热度、记 0。还有正常季就请求并写实测。
- `quote_exclude`：不能进台词。`maint.health_check` 会查。
- `restricted_ips`：这些 IP 的全部番都是受限番剧。

`ip.aliases` 是番剧别名的唯一维护处。番剧表不存别名。

热度报告：建议增加要求挖到的别名占比至少 `ALIAS_ADD_SHARE`，并且贡献热度达到本季精排角色从热到冷排第 `ALIAS_SEASON_PERCENTILE` 的那条线。建议精简里，角色手动别名低于这条线，或占比低于 `ALIAS_TRIM_SHARE`；番剧别名（已搜过的 `ip.aliases`）占比低于 `ALIAS_ANIME_TRIM_SHARE`。同番撞名只列合计至少 `REPORT_CLASH_MIN_HITS` 次的词，同 IP 角色简称至少 `REPORT_FRAGMENT_MIN_HITS` 次。

## 单番热度

`name_heat.py`。详情页现查和 `animedb/heat_all.py` 共用。

- 库里的番按 IP 写一个值（`ip.bili_heat`，各季共用）。时间窗从该 IP 最早一部开播到现在，不设 120 天上限。番剧系数用这个 IP 已开播的最新一季。
- 库外的番按名字。`HEAT_WINDOW_FROM`（2025-01-01）及以后开播的，从开播日起 `HISTORY_DAYS`（120）天；更早的算到现在。
- 搜索词是 IP 中文名和别名，不含日文名。库外的用清洗后的输入名。
- 不衰减，按播放量搜。遇到空包整次作废，不写半截结果。
- 同一 IP 或库外同一部番，一天内再查返回内存里的结果。所有请求共用一个队列，间隔 `COOLDOWN_SEC`（1 秒）。可以和跑榜同时进行，优先级更高（详情页 1，当季榜 2，其余 3）。

`HISTORY_DAYS` 不用于季榜。

## 往季、编号、受限番剧

下拉框从 `RANK_OPEN_FROM_YEAR`（2016）年 1 月起到当前档之前。番只出现在 `anime.season` 等于这一季的榜上。`season` 为空的不进任何季度，角色也不算。

默认勾选（`boards.py`，百分位是同季里评分人数更少的番占比，电视和剧场版一起排）：

- 往季：达到 `COUNT_RATING_PERCENTILE`（60）才勾。分数达到 `COUNT_RATING_SCORE_MIN`（7）的放到 `COUNT_RATING_SCORE_PERCENTILE`（40）。
- 当前季：达到 `COUNT_RATING_CURRENT_PERCENTILE`（30），不看分数。
- 没有开播日的不勾。有开播日的不足 `COUNT_RATING_MIN`（20）部时，按评分人数补到这个数。低于线的仍可手选。搜索词屏蔽的番用同一条线。

`ip_order` 只影响往季时间窗。分类只看 `data/ip_order_lists.json`：`main_force` 强制正篇，`null` 不编号，其余都算正篇。名字、tag、集数只在 `python -m backend.animedb.ip_order_plan` 的明细里列建议，不改分类。每个 IP 按开播日连续编 1..n。`--apply` 写库。

受限番剧 = `ip_order` 为 NULL 的番，加上 `restricted_ips` 里那些 IP 的全部番。判定只有 `restricted_anime.is_restricted_anime`。

- 初筛热度在当季不同 IP 里进前 `RESTRICTED_TOP_N`（5）：上番剧榜，角色正常排。
- 没进，或没勾选：不精排、不上番剧榜。名下角色照样精排，但只有在角色榜（男女分开、合并删人之前）进前 N 才留。拿掉之后男榜或女榜不足 15 人，按热度补回，直到 15 人。
- 同一角色同季有多次出场（同 IP 或跨 IP）只上榜一次：有不受限出场就用不受限的，同类里取热度高的。作品名用那一部的番名。
- 只跑角色时，用这一季已保存的番剧榜判（`off_board_cached`）。搜索词屏蔽且被判掉的，仍接到番剧榜尾（`force_tail`）。

## 重跑

整季走 `/api/rank`。只重算几个角色：

```
python -m maint.recompute_chars 2021-01 <角色 id…> [--yes]
```

走 `scope=char` 和 `run.only_char_ids`。拼接搜索的胜出词读这一季热度报告，没有的番用 IP 名。别的角色用存档热度。和整跑的差别：没有番剧视频补进角色；泛用 tag 只在这几个角色之间判；存档里没有的受限角色补不回来；不写热度报告。默认只打印，`--yes` 才写，写前备份到 `cache/heat/backup/`。

已有榜单补榜尾：`python -m maint.apply_banned_slots <季度…|all> [--apply]`。

`热度榜测试.py` 在 8766 开一个本地页，勾选和网站同一套，精排放大到 30 部，角色只精排进了番剧精排的番。不写 `cache/heat/deep_heat_*.json`，不写库。和网站不要同时算榜。
