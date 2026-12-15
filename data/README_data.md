# data

## 文件

- `anime.db`：番剧库。`FJ_ANIME_DB` 可换成测试副本。
- `web.db`：运行数据。`event` 事件，`stat` 访问统计，`daily` 日表，`visitor` 访客，`song` 背景音乐累计。`visitor.admin` 在进程第一次打开这个库时按 `admins.json` 重算。
- `talk.db`：以角色之名。`identity`、`post`、`post_like`、`roll_vid`、`roll_ip_day`、`quote`。
- `alias_log.db`：常用名增删。表 `alias_op` 只追加，不改 `ip.aliases` / `character.aliases`。
- `settled.json`：不常改。`ban_pool_groups` 共用禁用池，`bili_heat_overrides` 库热度封禁，`quote_exclude` 台词禁入，`restricted_ips` 受限 IP，`bgm_score_from` 评分借用，`start_date_fixed` 开播日人工定（先行配信整季提前放出的番按先行日归季、算时间窗，refresh_entries 不覆盖）。
- `tuning.json`：常改。`name_rules` 灰名单、系数和片段黑名单，`alias_blocklist` 屏蔽词，`easter_chars` 彩蛋，`ban_takedown` 视频下架，`ban_blocked` 搜索词屏蔽。分组只方便手改，加载时拼回集合。
- `ip_order_lists.json`：`ip_order` 的点名表（`main_force`、`null`，按 `bgm_id`）。`backend/animedb/ip_order_plan.py` 只按它分类。
- `admins.json`：站长访客号和网段。不进 git。跑榜冷却只认访客号。
- `roll_override.json`、`maint_no_cooldown.json`：运行时文件，不进 git。
- `sensitive/`：发帖敏感词，一行一个。`backend/server/talk.py` 启动时读。
- `backups/`：库备份。`anime_*.db` 写库前自动备份，只留最新 5 份；同一个 `FJ_BACKUP_BATCH` 下的多条命令只备份一次。
- 缓存在 `../cache/`（`curve`、`heat`、`bgm_api`、`pick`、`reports`、`logs`）。

各 JSON 段首的「说明」是注释，代码不读。

## anime.db

- `anime`：主键 `bgm_id`。只收 TV、网络动画和剧场版。主要字段：`ip_id`、`ip_order`、`mal_id`、`name_cn` / `name_jp` / `name_en`、`season`、`start_date` / `end_date`、`studio`、`tags`、`bgm_score`、`bgm_votes`、`episodes`、`type`。B站热度在 `ip` 表。
- `ip`：`name_cn` / `name_jp`、`aliases`、`source_type`、`pixiv_illusts`、`pixiv_query`、`bili_heat` / `heat_updated_at`。
- `character`：`bgm_char_id`、`ip_id`、`name_cn` / `name_jp`、`aliases`、`gender`（`male` / `female`；空则不上角色榜）。
- `appearance`：`bgm_char_id`、`bgm_id`、`role`（主角 / 配角 / 客串 / 闲角）。
- `deleted_link`：删过的角色或出场，避免 `import-leads` 挂回。
- `model_train`：每部番一行。`bgm_id`、`ip_id`、`mal_id`、开播/完结日、`s2_announce_date`、`anime_drive`（C/B/A/S/SS）、`bili_heat`、`pixiv_illusts`、`mal_score` / `mal_members`、`source_type`、`studio`、`streaming` / `tags`、`status`。

热度榜公共结果在 `cache/heat/deep_heat_*.json`，不写进这张库。视频下架和搜索词屏蔽在 `tuning.json`。

`model_train.status` 五种：`sequel`、`announced`、`unannounced`、`completed`、`excluded`。训练和排名怎么用它们，见 [backend/curve/README_curve.md](../backend/curve/README_curve.md)。

番剧条目用 `backend/animedb/add_entries.py`、`refresh_entries.py`。角色和出场用 `backend/animedb/chars.py`。全库热度用 `heat_all.py`。`model_train` 直接改库。

## 约定

时间按北京时间写入，用 `backend/lib/timeutil`。读写库用 Python 的 `sqlite3`；只读用 `backend.lib.db.read_only()`。

改库前先备份。服务开着也可以：

```
python -c "import sqlite3; s=sqlite3.connect('data/anime.db'); d=sqlite3.connect('data/backups/anime_说明_日期.db'); s.backup(d)"
```

整包快照：`python -m maint.backup`。它会把四个库和两份 JSON 打到 `data/backups/snapshots/`，并清理 `data/backups/` 顶层较旧的零散备份。先加 `--dry-run`。

库文件变了之后，续作曲线按指纹决定要不要重算，季度目录下次请求时重新读库。
