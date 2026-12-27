import { ArrowUpRight, ChevronDown, Play } from "lucide-react"
import type { Period, TopVideo } from "../../api/types"
import { formatHeat, formatNumber, formatPercent } from "../../lib/format"
import { emptyReason, isBlocked, rankChange, videoSummary, type EvidenceMetrics } from "./evidence"

function direction(value: number | null) {
  return !value ? undefined : value > 0 ? "rise" : "fall"
}

function Metrics({ metrics }: { metrics: EvidenceMetrics }) {
  const { rank, change, rankText, scoreText } = rankChange(metrics)
  return <>
    <dl className="rank-metrics">
      <div><dt>相关投稿</dt><dd>{formatNumber(metrics.videoCount)}</dd></div>
      <div><dt>UP 主</dt><dd>{formatNumber(metrics.upCount)}</dd></div>
      <div><dt>本榜分位</dt><dd>{formatPercent(metrics.seasonPct)}</dd></div>
      <div><dt>历史分位</dt><dd>{formatPercent(metrics.historyPct)}</dd></div>
    </dl>
    <p className="rank-change">
      {rankText || scoreText ? <>
        较对照榜 · {rankText && <span className={direction(rank)}>{rankText}</span>}
        {rankText && scoreText && " · "}
        {scoreText && <span className={direction(change)}>{scoreText}</span>}
      </> : "暂无可对比的榜单记录"}
    </p>
  </>
}

function Method({ weekly }: { weekly: boolean }) {
  return <details className="evidence-method">
    <summary>热度怎么算？<ChevronDown size={15} aria-hidden /></summary>
    <p>B 站投稿按 BV 号去重，综合播放量和互动表现计分。{weekly
      ? "周榜侧重近 7 天的热度。视频发布满 7 天时，时间权重降至一半，更早的投稿仍能贡献热度。"
      : "新季榜从作品首播或核定上映日前 30 天开始收录投稿。视频发布满 90 天时，时间权重降至一半。历史批次的收录起点可能不同。"}</p>
    <p>同一 UP 主的多条得分先平方求和，再开平方。缺少账号 ID 时，每条投稿单独算一组。多部作品或角色共用的热门投稿可能折减贡献。</p>
    <p>分位越高，排名越靠前。历史分位只比较各季最新的同类{weekly ? "周榜" : "季榜"}。{weekly
      ? "涨跌优先对比同季至少早 12 小时的最近一期周榜，缺少时使用上一版。"
      : "涨跌对比同季上一版。历史榜单可能经过重算。"}</p>
  </details>
}

export function VideoEvidence({ videos, metrics, period }: {
  videos?: TopVideo[] | null; metrics?: EvidenceMetrics; period?: Period
}) {
  if (isBlocked(metrics)) return <div className="evidence">
    <p>受 B 站屏蔽影响，无法完整统计当季投稿。此条人工补录至第 10 名，不显示热度。</p>
  </div>
  const { clips, total, ranked } = videoSummary(videos)
  const count = metrics?.videoCount
  if (!metrics && !clips.length) return null
  return <div className="evidence">
    {metrics && <Metrics metrics={metrics} />}
    {clips.length ? <>
      <div className="evidence-head">
        <h3>{ranked ? "贡献最高的" : "可查看的"} {clips.length} 条投稿</h3>
        {total !== null && <b>合计 {formatPercent(total)}</b>}
      </div>
      {total !== null && <div className="evidence-bar" aria-hidden>
        {clips.map((v, idx) => <i key={v.bvid} data-index={idx + 1}
          style={{ width: (v.share ?? 0) * 100 + "%" }} />)}
      </div>}
      {clips.map((v, idx) => <a key={v.bvid} rel="noopener noreferrer" target="_blank"
        href={"https://www.bilibili.com/video/" + encodeURIComponent(v.bvid)}>
        <span className="evidence-num" data-index={idx + 1} aria-hidden>{idx + 1}</span>
        <div>
          <strong title={v.title}>{v.title}</strong>
          <small>
            <span title={v.author}>UP · {v.author}</span>
            {v.date && <time dateTime={v.date} title="投稿日期（北京时间）">{v.date}</time>}
            <span className="video-plays"><Play size={11} aria-hidden />{formatHeat(v.play)} 播放</span>
          </small>
        </div>
        <b aria-label={"热度占比 " + formatPercent(v.share)}>{formatPercent(v.share)}</b>
        <ArrowUpRight size={14} aria-hidden />
      </a>)}
      <p className="evidence-note">
        占比按{metrics ? metrics.charId ? "该角色" : "该作品" : "该条目"}的总热度计算。
        {count != null && count > clips.length ? "其余 " + formatNumber(count - clips.length) + " 条未展示。" :
          count == null && "最多展示 3 条投稿。"}
      </p>
    </> : metrics && <p className="evidence-empty">{emptyReason(metrics)}</p>}
    {metrics && <Method weekly={period === "weekly"} />}
  </div>
}
