<p align="center">
  <a href="https://aniheat.dev"><img src="frontend/public/aniheat.svg" width="360" alt="AniHeat"></a>
</p>

# AniHeat · 番剧热度榜与续作预测

[在线体验](https://aniheat.dev) · [续作预测](https://aniheat.dev/#/sequel) · [本地运行](#本地运行) · [运维指南](OPERATIONS.md) · [源码许可 Apache-2.0](LICENSE)

AniHeat 从 B 站视频中追踪番剧和角色的讨论热度，用历史动画数据估计一部作品推出续作的可能性。网站由 FastAPI、React 和 TypeScript 构建。

## Heat Engine · 热度引擎

引擎用作品名和别名检索视频，去重并匹配番剧与角色。每条视频的得分由播放量、互动质量和投稿时间共同决定。

```text
单条视频得分 = √播放量 × 互动质量 ÷ (1 + (投稿天数 / 衰减天数)²)
```

互动质量参考同批视频的点赞、收藏、弹幕和评论基准。引擎先将同一 UP 主的视频得分平方求和再开方，最后汇总各 UP 主的贡献，减轻集中投稿对排名的影响。

周榜每天北京时间 04:00 更新，采用 7 天衰减，季榜采用 90 天衰减。以周榜为例，其他条件相同时，发布 7 天的视频保留一半权重，14 天后仍保留 20%。持续有人观看的老视频也能贡献热度。

[采集与匹配](backend/heat/engine.py) · [热度计算](backend/heat/scoring.py) · [角色归属](backend/heat/character.py)

## Kizashi 2.4 · 续作预测

Kizashi 结合历史续作记录、作品属性和多平台热度指标，估计一部动画最终推出续作的概率。时间曲线再结合距完结的时间，估计续作可能在哪个阶段公布。

作品完结后迟迟没有官宣，曲线会随等待时间更新，同时保留多年后才公布续作的可能性。预测窗口表示模型估计的官宣时段，实际制作与播出安排以官方消息为准。

[训练代码](kizashi/training/) · [推理与曲线](kizashi/inference/) · [模型权重](kizashi/weights/)

## 目录与命名

- `frontend/public/aniheat.svg` 是热度页的正式标志，渐变直接定义在文件中。前端组件使用 PascalCase，静态资源使用小写英文文件名。
- `backend/` 负责 API、榜单计算和数据读写，`kizashi/` 负责续作模型，`proxy/` 管理代理。
- `scripts/` 放部署和周榜入口，`scripts/maintenance/` 放手动维护工具。Python 模块使用 snake_case。
- `data/` 保存业务数据与备份，`cache/` 保存测试缓存、报告和临时构建产物，`secrets/` 仅存本地凭据。

## 本地运行

使用 Python 3.12 和支持 Vite 8 的 Node.js。仓库包含训练与推理代码和两份模型权重，未附原始训练数据或业务数据库。启动前需要在本地准备 V2 业务库、封面库和私有配置。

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

## 许可证

AniHeat 的原创源代码采用 [Apache License 2.0](LICENSE)，包括热度引擎、Kizashi 训练与推理代码、前后端和维护脚本。使用和分发时请遵守许可证中的声明保留和修改标注要求。

- [Kizashi 模型权重](kizashi/weights/README.md) 单独管理，未随源码授予 Apache-2.0 许可。
- AniHeat 的标志与图标不在源码许可范围内。源码许可不授予以 AniHeat 品牌推广衍生产品的权利。
- 第三方依赖和素材遵循各自的许可条款。
