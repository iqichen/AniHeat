# 番剧库

网站、热度榜、续作曲线共用 `data/anime.db`。测试可设 `FJ_ANIME_DB` 指向副本。全量建库脚本不在本仓库，现库只做增量。

## 表

- `anime`：在库番剧，只收 TV、网络动画、剧场版。主键 `bgm_id`。不存别名，不存 B站热度。`season` 为空的不进任何季度目录。
- `ip`：系列。`anime.ip_id` 归属，`anime.ip_order` 是正篇序号（见 [热度排行](../rank/README_rank.md)）。`aliases` 是番剧别名的唯一维护处，同时是搜索词。`source_type` 是原作类型。`pixiv_query` 空则更新 Pixiv 作品数时用 `name_jp`。`bili_heat` / `heat_updated_at` 是整个 IP 各季共用的 B站热度。档位 `anime_drive` 只在 `model_train`。
- `character` / `appearance`：角色和出场。`gender` 为空不上角色榜。跑榜只认主角和配角。
- `deleted_link`：`chars delete` / `unlink` 写入。`bgm_id = 0` 表示整个角色。`import-leads` 不挂回；`link` 或 `add --role` 会清掉对应记录。
- `model_train`：续作模型的训练表。字段和状态见 [data/README_data.md](../../data/README_data.md)、[续作曲线](../curve/README_curve.md)。

手工名单不在库里：`data/settled.json`、`data/tuning.json`，由 `lib/manual_lists.py` 读。

## 目录从哪来

`catalog_sync.rows_for_season`：`anime.season` 等于这一季的番。不联网，没有季度缓存。剧场版 / movie 当 movie，其余当 tv。库里没有的季度目录为空。热度榜结果只留在 `cache/heat/`，不写回番剧表。详情页热度先读 `ip.bili_heat`，没有再按 IP 现查并写回。

搜索词是 IP 中文名加上这一轮常用名。常用名默认是 `ip.aliases`，网页提交的只替换这一轮的别名，不写库。日文名不搜。展示用 `anime.name_cn`。

## 维护

在项目目录执行。写库的命令默认只预览，`--yes` 才写，写前备份到 `data/backups/`（`anime_*.db` 只留最新 5 份）。一次操作只备份一次：单条命令整批只备份一次；连着跑多条命令时先 `export FJ_BACKUP_BATCH=$(date +%s)`，这一批只在第一条前备份。

```bash
python -m backend.animedb.refresh_entries --season 2026-10
python -m backend.animedb.refresh_entries --season 2026-07 2026-10 --yes
python -m backend.animedb.refresh_entries --all --dump dump-2026-10-20.zip --yes
python -m backend.animedb.add_entries 512345 --season 2026-10 --yes
python -m backend.animedb.heat_all
python -m backend.animedb.ip_order_plan [--apply]
python -m backend.animedb.chars -h
```

- `refresh_entries`：只改已有番剧行，不新增。默认不刷中日文名和标签。评分借用在 `data/settled.json` 的 `bgm_score_from`（如妖精的尾巴 ZERO 用第二季的分数和人数）。`--dump <dump.zip|subject.jsonlines>` 只刷 `bgm_score` / `bgm_votes`，读 Bangumi Archive 的 dump，不联网；人数是 `score_details` 各档相加。
- `add_entries`：按 `bgm_id` 新增。只收 TV / 网络 / 剧场版。已在库的跳过。`--yes` 之后自动 `chars import-leads`，只挂 Bangumi 标为「主角」的角色。
- `heat_all`：按 IP 算 B站热度并写入 `ip.bili_heat`。会请求 B站。默认间隔 0.6 秒，近期已有热度的跳过。8765 上有排行在跑或排队时先等。同一部被拦两次就跳过，连续多部被拦才停。
- `ip_order_plan`：按 `data/ip_order_lists.json` 重编 `ip_order`。默认只打印，明细在 `cache/maint/ip_order_plan.txt`。
- `chars`：角色和出场。Bangumi 没给的中文名或性别必须用参数给。没有 Bangumi 页面的用 `add <id> --manual`，id 从 900000000 起。声优不入库。每次调用整批校验，出错整批不写，只备份一次。`rename` 默认不把旧名留作别名，要留加 `--keep-old`。

Bangumi 响应缓存在 `cache/bgm_api/`。
