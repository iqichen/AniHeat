# AniHeat · 番剧数研所

AniHeat 2.6.5 以 FastAPI 同时提供网站和 API，前端使用 React、TypeScript 和 Vite。热度榜按季度和周榜展示番剧与角色，Kizashi 2.4 提供续作概率和时间曲线。应用版本见 `backend/version.py`，模型版本见 `kizashi/version.py`。

## 目录与命名

- `frontend/public/aniheat.svg` 是热度页的正式标志，渐变直接定义在文件中。前端组件使用 PascalCase，静态资源使用小写英文文件名。
- `backend/` 负责 API、榜单计算和数据读写，`kizashi/` 负责续作模型，`proxy/` 管理代理。
- `scripts/` 放部署和周榜入口，`scripts/maintenance/` 放手动维护工具。Python 模块使用 snake_case。
- `data/` 保存业务数据与备份，`cache/` 保存测试缓存、报告和临时构建产物，`secrets/` 仅存本地凭据。

## 本地运行

使用 Python 3.12 和支持 Vite 8 的 Node.js。仓库只含代码和两份轻量模型参数。启动前需要在本地准备 V2 业务库、封面库和私有配置。

| 文件 | 用途 |
| --- | --- |
| `data/anime.db` | 番剧、角色、排名、视频证据和预测快照 |
| `data/covers.db` | 封面、头像和可重建的小图，须与主库 ID 一致 |
| `data/tuning.json` | 下架与屏蔽标记 |
| `data/settled.json`、`data/ip_order_lists.json` | 维护检查和 IP 排序 |
| `data/web.db` | 服务按需建立的统计、事件和强制刷新冷却记录 |

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m scripts.pack
.venv\Scripts\python -m pytest -q
.venv\Scripts\python serve.py
```

默认监听 `127.0.0.1:8765`。管理入口是 `/#/admin`，通过环境变量 `ANIHEAT_ADMIN_TOKEN` 配置随机口令。未配置且无本地口令文件时，管理接口关闭。集成测试依赖已有的 2026 年 10 月季榜。测试使用独立的 `tests/.tmp/`，不要在其中放其他文件。

## 运维

在项目根目录运行。生产服务器只安装 `requirements.lock.txt` 中的运行依赖，训练和标注工具留在本地。

| 命令 | 作用 |
| --- | --- |
| `python -m scripts.pack` | 执行 npm ci、类型检查和前端构建，生成 `cache/aniheat.tar.gz`。不打包数据库、配置凭据或采集缓存 |
| `python -m scripts.snapshot` | 在线备份主库和封面库，验证完整性、外键、模型和模拟榜标志，附上三份配置。输出目录属于私有数据 |
| `python -m scripts.maintenance.health_check` | 检查名单和基础数据。重名或外站字段缺失会列为警告 |
| `python -m backend.web.cover_store --previews` | 从本地原图补齐列表小图，不请求外站 |
| `python -m scripts.weekly --day 2026-12-16` | 按北京时间当天 04:00 截止投稿，用采集时的累计互动量补跑。成功后会切换当前榜，请在隔离副本按日期从早到晚运行，验收后发布 |
| `python -m scripts.weekly --check` | 只检查北京时间当季的可用目标 |
| `python -m scripts.weekly` | 当天已有合格周榜则跳过。加 `--force` 可重跑。搜索质量不合格或三榜不完整时保留上一版 |
| `python -m scripts.check --url https://aniheat.dev` | 验证页面资源、三榜、封面、曲线、档案和匿名访问限制 |
| `bash scripts/deploy.sh --check` | 在服务器检查依赖、数据和服务。首次安装使用备用端口，已有实例直接验收本机和公网 |

周榜使用 7 天衰减参数，投稿超过 7 天仍可能计分。季榜使用 90 天参数。推理服务按北京时间跨日或输入变化重算，计算期间继续使用已发布结果。数据库启用 SQLite WAL，迁移时使用在线快照。

### 首次部署到 Ubuntu

1. 本地生成代码包与数据快照。通过 SSH 分开传输，将代码包解到 `/home/aniheat/aniheat`，快照文件放在该目录的 `data/`。后续更新代码时保留线上业务库，避免覆盖新榜单。
2. 在服务器项目目录执行 `python3 -m venv .venv` 和 `.venv/bin/python -m pip install -r requirements.lock.txt`。创建仅服务账户可读的 `admin.env`，写入 `ANIHEAT_ADMIN_TOKEN=<随机口令>`。
3. 使用已有 Cloudflare Tunnel 转发到 `http://127.0.0.1:8765`。采用代理池时，单独配置 `proxy/` 私有订阅和节点，并安装 `proxy/systemd/` 中的服务。模板里的账户和绝对目录须与部署环境一致。
4. 执行 `bash scripts/deploy.sh --activate`。脚本先在本机 18765 端口验收，再启动网站和定时器。已运行的站点执行此命令只做检查。更新代码后用 `sudo systemctl restart aniheat` 重载，执行 `bash scripts/deploy.sh --check` 验收。
5. `aniheat-weekly.timer` 每天北京时间 04:00 调用周榜脚本。用 `systemctl list-timers aniheat-weekly.timer` 查看下一次时间，用 `journalctl -u aniheat-weekly.service` 检查结果。

## GitHub 收录范围

提交源代码、测试、运维脚本、无密钥的服务模板、依赖清单与锁文件、前端公共资源，以及当前模型的两份轻量参数。只加载可信的模型文件。更换模型时同步检查 `.gitignore` 中的许可文件名。

`secrets/`、`data/`、`docs/`、`cache/`、环境文件、代理订阅和身份、完整训练产物、依赖目录、构建输出及部署包留在本地或服务器。发布前用 `git status --short --untracked-files=all` 和 `git diff --cached --stat` 核对。
