# AniHeat v2.0.0（番剧数研所）

面向移动端的番剧双核情报平台：**当下季度热度（Heat Index） × 未来续作概率（Kizashi 2.0）**。

> 本仓库仅包含平台代码、算法管线与轻量线上模型参数，**不包含原始数据库与采集缓存**。

---

## 核心特性

- **纯移动端深色界面**：`max-w-[460px]` 移动端原生体验，覆盖总览四象限、季度热度榜、续作预测曲线与单番档案页。
- **Kizashi 2.0（兆し）纯客观续作生存模型**：
  - 基于 **EM Mixture Cure** 生存架构 + **7 参数条件时间曲线**（按跨市场客观热度与原创属性动态调节官宣时间分布）；
  - 严格剔除人工主观评级与单一社区互动偏置，采用 **15 个纯客观因果特征**（中/日/欧美跨市场去通胀热度、制作委员会结构、监督/制作公司折内先验、原作卷数储备、原创故事完结度等）；
  - 未来时间切分 `time_23 AUC = 0.871`，全量 `OOF AUC = 0.876`，新番校准误差 `ECE10 < 5%`。
- **V2 单库架构**：`data/anime.db` 统一存储番剧、角色、44 季三榜与 Kizashi 2.1 预测快照，使用 FastAPI + Uvicorn 部署。

---

## 目录结构

```text
aniheat/
├── serve.py           # 单进程服务入口（FastAPI + 前端静态资源）
├── kizashi/           # 独立续作预测模型包（inference / training / weights）
├── backend/           # 业务后端（web API / db_v2 / heat_index / ingest / rank / lib）
├── frontend/          # 纯移动端 React + Vite + TypeScript 前端
├── maint/             # 运维巡检脚本
├── proxy/             # 代理池与节点调度模板
└── tests/             # 自动化测试套件
```

---

## 快速启动

```bash
# 1. 安装后端依赖
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt

# 2. 构建前端
cd frontend && npm install && npm run build && cd ..

# 3. 启动服务（需自行准备 data/anime.db 和 data/quotes.json）
python serve.py
```

### 模型训练与曲线生成

```bash
# 运行单轮进化实验并晋级线上权重
python -m kizashi.training.round --promote --write-version

# 全量重算续作概率曲线
python -m kizashi.inference.build
```
