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

Python 3.12 环境需要能导入同级 AniDB 下的 anidb 包。开发环境在项目根目录运行 `python -m pip install -r requirements-dev.txt`。Linux 服务按 requirements.lock.txt 安装依赖并配置 AniDB 包路径。自定义目录通过 ANIDB_PATH、ANIHEAT_RESULTS 和 ANIECHO_RESULTS 指向各自的库。ANIHEAT_ANIME_DB 仅用于独立单库测试，部署时留空。

## AniDB 读取与离线验收

共享资料库的底层格式仍为 `schema_meta.schema_version=2`。当 `catalog_revision` 声明 `reader=3` 时，AniHeat 通过同级 AniDB 的 `anidb.catalog` 包和 `catalog_*` 视图读取资料。没有 V3 标记的拆分库和独立 V2 测试库沿用旧读法。若读取版本不受支持或契约残缺，先核对包与资料库是否配套，勿手工修改版本号。

外部编号可对应多个版本。榜单和预测按 `anime_id` 关联，出演按 `anime_id` 与 `char_id` 关联。新榜沿用 AniHeat 白名单，热门标记不自动增删参榜资格。隐藏角色不展示，历史榜原始记录保留。来源观察、展示译名不会自动加入匹配词或改动热度日历。

V3 详情按带时区的查询时刻逐字段取最新有效值，保留零值和空值。作品指标与 Pixiv 来自 AniDB，B 站热度来自 `heat.ip_heat`。实时缓存只接受 measured、confirmed_empty、rule_override，批量刷新另要求来源为 bili_v2。旧指标的采集时刻不能证明当时已入库。

运行 `python -B -m pytest -q tests/test_catalog_v3.py tests/test_catalog_metrics.py` 可用独立夹具验证。完整网站测试还需要已发布的历史榜单和预测副本。启动前将 ANIDB_PATH、ANIHEAT_RESULTS 和 ANIECHO_RESULTS 同时指向隔离副本，清除单库覆盖项，将封面副本放在资料库同目录，并把 ANIHEAT_WEB_DB 和 ANIHEAT_TRAFFIC_DB 指向独立的临时文件。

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

## B 站代理与本地试算

B 站搜索、详情、标签和节点探测都使用代理。先用 `python -m proxy.local_pool --status` 检查本机服务。已有本地配置时，可在单独终端运行 `python -m proxy.local_pool`，结束时按 Ctrl+C。代理池只使用启用的节点，出口共用限速额度。代理全部冷却时等待，节点表缺失或全部离线时报告失败。旧环境变量 `ANIHEAT_BILI_DIRECT` 不能开启直连。

在隔离副本上运行 `python -m backend.heat.engine --season 2026-10 --no-publish` 可以检查当季召回。核对检索覆盖、去重稿件、独立 UP 主和头部投稿，再对比名次。视频发布时间决定是否落在统计窗口内，今天查询到的播放量只能用于本次试算。

角色别名从严收录。先确认角色有上榜潜力且主名太长，再用作品词召回的同一批投稿去重，比较采用与撤掉简称后的角色热度。独立贡献约占 20% 可作为参考。单搜简称会放大它的份额。近似音译优先选择一个常用主名，不因拼写差异增加检索词。清理重复项时保留 `bare_ok` 和 `deny` 的匹配作用。

## 同季度的系列榜位

从计分修订 `20261229-c15` 起，季榜与周榜都按当季的 `ip_id` 合并。每个版本先按自己的上映窗口、检索词和电影片名筛选。需要片名证据却只有泛系列稿的电影不向合并池贡献热度。不同系列即使同名也不合并。

单版计分最高的作品作为代表，同分取较小的 `anime_id`。首轮合并后，默认对前 20 个系列补搜，覆盖入选系列中首屏检索成功的各个版本。各版命中的同一 BV 只保留一条完整记录，全系列统一按 UP 主聚合、分配跨系列热门投稿的贡献，再计算排名和分位。代表作切换时沿用同系列的上期名次。角色的出场归属仍按实际作品判断，同名主角折算保持原值。

用 `--no-publish --dump-cache` 在隔离环境验收。对比窗口、独立 BV 数、UP 数、代表作和头部贡献，核对缓存重放与本次计算一致。已有榜单保留原值，合并逻辑在新计算时生效。

## 周榜采集检查

用 `journalctl -u aniheat-weekly.service -n 40` 查看最近一次采集。每个搜索页在连接失败或超时后最多补试一次，共享同一请求的任务一起等待。正常无结果、翻过末页和平台拒绝均不触发单页补试。

已发布批次的 `ranking_run.stats_json` 在 `search_health` 中记录逻辑页数、补试原因、恢复页数、最终失败分类和最多 12 条失败样例。同一页覆盖多部作品时按作品分别统计。排查漏榜时先看 `missing_work_outcomes`，再按样例中的作品编号、检索词、排序和页码核对。旧批次没有这些字段时沿用原统计。

## 更新与回退

1. 使用 `python -m scripts.pack` 构建 cache/aniheat.tar.gz。此包仅含网站和热度引擎运行文件。AniDB 库与 AniEcho 推理程序独立交付，权重只从可信渠道安装。
2. 升级前保存代码、systemd 单元和一致性快照。使用 `python -m scripts.snapshot` 备份四个业务库及配置，另行备份 traffic.db 与 web.db。每个 SQLite 文件独立备份，需要同一时点时先停写。
3. 在隔离目录和备用端口执行检查，确认当前榜单、预测批次、图片与管理员访问。更新代码时保留线上数据、平台凭据、代理身份和管理员环境文件。禁止使用开发快照直接覆盖线上历史。
4. 模板位于 scripts/systemd 和 AniEcho/systemd。按目录调整文件权限，检查 systemd 沙箱内数据库是否可读。运行中的实例使用 `bash scripts/deploy.sh --check` 验收。需要回退时恢复配套的代码、数据和服务单元，保留切换后新增的流量与业务数据。

代码发布与线上部署分开执行。Git 推送不会自动触发服务器更新。
