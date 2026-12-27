# AniHeat 3.0 运维

## 组件和目录

网站负责热度榜和查询。AniDB 提供公共资料、图片及 Python 访问库。AniEcho 运行 Kizashi 并发布预测。AniDB 是私有依赖，三者的仓库均不包含生产数据和凭据。

| 路径 | 用途 |
| --- | --- |
| ~/aniheat | 网站、热度引擎、.venv 和 proxy |
| ~/AniHeat | Linux 上指向 ~/aniheat 的同级项目入口 |
| ~/AniDB | anidb 包、data/anime.db、data/covers.db |
| ~/aniheat/data | heat.db、榜单配置以及访问统计与运行数据 |
| ~/AniEcho | 推理程序、私有权重、cache 和 data/echo.db |

Python 3.12 环境需要能导入同级 AniDB 下的 anidb 包。开发环境在项目根目录运行 `python -m pip install -r requirements-dev.txt`。Linux 服务按 requirements.lock.txt 安装依赖并配置 AniDB 包路径。自定义目录通过 ANIDB_PATH、ANIHEAT_RESULTS 和 ANIECHO_RESULTS 指向各自的库。不要用 ANIHEAT_ANIME_DB 指向旧版单库。

## 本地预览

在 AniHeat 根目录运行。前端可以单独构建。启动网站还需要上述 AniDB 包、资料库和榜单库，显示预测需要 AniEcho 发布的数据。

```sh
npm ci --prefix frontend
npm run build --prefix frontend
python -m pip install -r requirements.txt
python serve.py --preview --port 8766
```

打开 [本地预览](http://127.0.0.1:8766)。预览模式关闭后台采集。

## 日常验收

在项目根目录使用虚拟环境。管理验收只允许在服务器通过回环地址执行。

```sh
python -m scripts.maintenance.health_check
python -m scripts.weekly --check
python -m scripts.check_local
python -m scripts.check --admin
python -m scripts.check --url https://aniheat.dev
systemctl status aniheat aniecho --no-pager
systemctl list-timers aniheat-weekly.timer aniheat-proxy-refresh.timer --no-pager
```

aniheat-weekly.timer 在北京时间 04:00 触发周榜，采集质量不足时保留上次结果。aniecho.service 由 [AniEcho](https://github.com/iqichen/AniEcho) 提供，监听跨日和资料变化。停用 AniEcho 时，网站继续读取上批预测。可在 AniEcho 目录用 `python -m kizashi` 发布一次。

## 周榜采集检查

用 `journalctl -u aniheat-weekly.service -n 40` 查看最近一次采集。每个搜索页在连接失败或超时后最多补试一次，共享同一请求的任务一起等待。正常无结果、翻过末页和平台拒绝均不触发单页补试。

已发布批次的 `ranking_run.stats_json` 在 `search_health` 中记录逻辑页数、补试原因、恢复页数、最终失败分类和最多 12 条失败样例。同一页覆盖多部作品时按作品分别统计。排查漏榜时先看 `missing_work_outcomes`，再按样例中的作品编号、检索词、排序和页码核对。旧批次没有这些字段时沿用原统计。

## 更新与回退

1. 使用 `python -m scripts.pack` 构建 cache/aniheat.tar.gz。此包仅含网站和热度引擎运行文件。AniDB 库与 AniEcho 推理程序独立交付，权重只从可信渠道安装。
2. 升级前保存代码、systemd 单元和一致性快照。使用 `python -m scripts.snapshot` 备份四个业务库及配置，另行备份 traffic.db 与 web.db。每个 SQLite 文件独立备份，需要同一时点时先停写。
3. 在隔离目录和备用端口执行检查，确认当前榜单、预测批次、图片与管理员访问。更新代码时保留线上数据、平台凭据、代理身份和管理员环境文件。禁止使用开发快照直接覆盖线上历史。
4. 模板位于 scripts/systemd 和 AniEcho/systemd。按目录调整文件权限，检查 systemd 沙箱内数据库是否可读。运行中的实例使用 `bash scripts/deploy.sh --check` 验收。需要回退时恢复配套的代码、数据和服务单元，保留切换后新增的流量与业务数据。

代码发布与线上部署分开执行。Git 推送不会自动触发服务器更新。
