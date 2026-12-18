# AniHeat 运维指南

项目与仓库名为 `AniHeat`，热度引擎为 AniHeat Engine，续作预测模型为 Kizashi。npm 包、服务、Linux 账户和路径使用 `aniheat`。

从 2.8.0 起，项目环境变量统一使用 `ANIHEAT_` 前缀。升级时同步修改服务环境和 `alert.env` 中的旧前缀，保留原值。数据库覆盖项为 `ANIHEAT_ANIME_DB`、`ANIHEAT_WEB_DB` 和 `ANIHEAT_TRAFFIC_DB`。

代理订阅刷新使用 `proxy/systemd/aniheat-proxy-refresh.service` 和同名 `.timer`。安装到 `/etc/systemd/system/` 后执行 `sudo systemctl daemon-reload` 和 `sudo systemctl enable --now aniheat-proxy-refresh.timer`，确保只有一套刷新定时器运行。

在项目根目录运行。生产服务器只安装 `requirements.lock.txt` 中的运行依赖，训练和标注工具留在本地。

| 命令 | 作用 |
| --- | --- |
| `python -m scripts.pack` | 执行 npm ci、类型检查和前端构建，生成 `cache/aniheat.tar.gz`。不打包数据库、配置凭据或采集缓存 |
| `python -m scripts.snapshot` | 在线备份主库和封面库，验证完整性、外键、模型和模拟榜标志，附上三份配置。输出目录属于私有数据 |
| `python -m scripts.maintenance.health_check` | 检查名单和基础数据。重名或外站字段缺失会列为警告 |
| `python -m backend.web.cover_store --previews` | 从本地原图补齐列表小图，不请求外站 |
| `python -m scripts.weekly --day 2026-12-16` | 按北京时间当天 04:00 截止投稿，用采集时的累计互动量补跑。成功后会切换当前榜，请在隔离副本按日期从早到晚运行，验收后发布 |
| `python -m scripts.weekly --check` | 只检查北京时间当季的可用目标 |
| `python -m scripts.weekly` | 最近 30 分钟内已有当季合格周榜则跳过。加 `--force` 可重跑。搜索质量不合格或三榜不完整时保留上一版 |
| `python -m scripts.check --url https://aniheat.dev` | 验证页面资源、三榜、封面、曲线、档案和匿名访问限制 |
| `bash scripts/deploy.sh --check` | 在服务器检查依赖、数据和服务。首次安装使用备用端口，已有实例直接验收本机和公网 |

周榜使用 7 天衰减参数，投稿超过 7 天仍可能计分。季榜使用 90 天参数。推理服务按北京时间跨日或输入变化重算，计算期间继续使用已发布结果。数据库启用 SQLite WAL，迁移时使用在线快照。

## 首次部署到 Ubuntu

1. 本地生成代码包与数据快照。通过 SSH 分开传输，将代码包解到 `/home/aniheat/aniheat`，快照文件放在该目录的 `data/`。后续更新代码时保留线上业务库，避免覆盖新榜单。
2. 在服务器项目目录执行 `python3 -m venv .venv` 和 `.venv/bin/python -m pip install -r requirements.lock.txt`。创建仅服务账户可读的 `admin.env`，写入 `ANIHEAT_ADMIN_TOKEN=<随机口令>`。
3. 使用已有 Cloudflare Tunnel 转发到 `http://127.0.0.1:8765`。采用代理池时，单独配置 `proxy/` 私有订阅和节点，并安装 `proxy/systemd/` 中的服务。模板里的账户和绝对目录须与部署环境一致。
4. 执行 `bash scripts/deploy.sh --activate`。脚本先在本机 18765 端口验收，再启动网站和定时器。已运行的站点执行此命令只做检查。更新代码后用 `sudo systemctl restart aniheat` 重载，执行 `bash scripts/deploy.sh --check` 验收。
5. `aniheat-weekly.timer` 每天北京时间 04:00 调用周榜脚本。用 `systemctl list-timers aniheat-weekly.timer` 查看下一次时间，用 `journalctl -u aniheat-weekly.service` 检查结果。

## GitHub 收录范围

提交源代码、测试、运维脚本、无密钥的服务模板、依赖清单与锁文件、前端公共资源，以及当前模型的两份轻量参数。只加载可信的模型文件。更换模型时同步检查 `.gitignore` 中的许可文件名。

`secrets/`、`data/`、`docs/`、`cache/`、环境文件、代理订阅和身份、完整训练产物、依赖目录、构建输出及部署包留在本地或服务器。发布前用 `git status --short --untracked-files=all` 和 `git diff --cached --stat` 核对。
