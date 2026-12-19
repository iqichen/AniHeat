<p align="center">
  <a href="https://aniheat.dev"><img src="frontend/public/aniheat.svg" width="320" alt="AniHeat"></a>
</p>

<p align="center">
  <strong>B 站番剧与角色热度榜 + 动画续作概率预测</strong>
</p>

<p align="center">
  <a href="https://aniheat.dev"><strong>打开 aniheat.dev 在线体验</strong></a> ·
  <a href="https://aniheat.dev/#/sequel"><strong>查看续作预测</strong></a> ·
  <a href="OPERATIONS.md">运维与部署</a> ·
  <a href="LICENSE">Apache-2.0</a>
</p>

<p align="center">
  <a href="https://aniheat.dev"><img src="assets/readme-stage.png" width="300" alt="AniHeat 番剧与角色热度榜"></a>
  &nbsp;&nbsp;
  <a href="https://aniheat.dev/#/sequel"><img src="assets/readme-sequel.png" width="300" alt="Kizashi 2.4 续作预测"></a>
</p>

---

## 在这里能看什么？

- **B 站番剧与角色热度榜**：收录 **2016 年至今共 44 季**的番剧、男角色、女角色三榜，既有每日更新的**近 7 天周榜**，也有沉淀整季口碑的**季度榜**。每一条上榜记录都可以点开查看真实的 B 站热门视频依据，不做黑箱打分。
- **Kizashi 2.4 续作预测**：基于十余年日本动画续作历史与多平台热度，估算你喜欢的完结番**推出下一季的概率**以及**大概率在什么时候官宣**。
- **番剧与角色档案**：按作品、角色或 IP 一键搜索，查看跨季热度起伏与各平台评价。

---

## AniHeat Engine 如何计算热度？

AniHeat Engine 直接统计 B 站上的二创、解说与讨论投稿，尽量还原观众真实的讨论热度，而不是单纯比拼总播放量：

- **不只看播放量**：每条视频会综合播放量以及点赞、收藏、弹幕、评论的互动表现，过滤掉纯靠标题党“水播放”的视频。
- **防止单个 UP 主刷屏**：同一位 UP 主连续发很多条视频会被合并折算，榜单更看重**有多少不同的创作者在自发讨论**。
- **周榜看当下，季榜看长尾**：周榜每天北京时间 **04:00** 更新，侧重最近 7 天正在发酵的热度；季榜回看整季 90 天内的讨论，持续有人观看的优质老视频依然能贡献热度。

<details>
<summary>想看具体算法公式与对应源码？点这里展开</summary>

```text
单条视频得分 = √播放量 × 互动质量 ÷ (1 + (投稿天数 / 衰减天数)²)
```

- 互动质量参考同批视频的点赞、收藏、弹幕与评论基准；同一 UP 主名下的多条视频采用 L2 合并（平方求和再开方），再汇总全部 UP 主贡献。
- 周榜衰减天数为 7 天（发布 7 天保留 50% 权重，14 天保留 20%），季榜为 90 天。
- 对应源码：[采集与匹配](backend/heat/engine.py) · [热度计算](backend/heat/scoring.py) · [角色归属](backend/heat/character.py)

</details>

---

## Kizashi 2.4 续作预测怎么看？

很多观众追完一部喜欢的动画，最关心的就是“还会不会有下一季？大概还要等多久？”。

- **预测看什么**：模型结合了过去十几年动画的续作记录、B 站 / Bangumi / MAL / AniList 等多平台人气以及原作连载与体量，估算作品的**最终续作概率**。
- **等待曲线会随时间动态更新**：刚完结没官宣很正常；随着完结天数增加，如果一直没有消息，剩余概率会平滑回落，同时保留多年后“文艺复兴”的远期可能。页面中的「未来 30 天 / 90 天」代表模型估计的近期官宣窗口。
- **实测参考**：在历史验证集中，高概率预测整体表现稳定（详见页面内的历史验证记录）。所有预测均基于公开数据估算，**仅供参考，实际制作与播出安排请以官方消息为准**。

> [AniEcho](https://github.com/iqichen/AniEcho) 独立训练和发布 Kizashi 预测。AniHeat 读取已发布的预测摘要和曲线。

---

## 本地开发

AniHeat 3.0 使用 Python 3.12、Node.js 和 SQLite。网站需要独立的 AniDB Python 包和业务数据。AniDB 是私有依赖，公开仓库不包含数据库、模型权重或运行凭据。前端可独立安装依赖和构建。

在 AniHeat 目录运行以下命令。后端步骤要求有权限访问同级 AniDB 目录，已准备公共资料库和榜单库。预测展示还需要 AniEcho 发布的数据。

```sh
npm ci --prefix frontend
npm run build --prefix frontend
python -m pip install -r requirements.txt
python serve.py --preview --port 8766
```

打开 [本地预览](http://127.0.0.1:8766)。部署、路径与健康检查见 [运维指南](OPERATIONS.md)。

## 开源与许可

本仓库的原创代码采用 [Apache License 2.0](LICENSE)。AniHeat 标志和图标保留品牌权利。模型权重单独管理。
