import { ArrowUpRight, Play } from "lucide-react"
import type { TopVideo } from "../../api/types"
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
    {(rankText || scoreText) && <p className="rank-change">
      较上次 · {rankText && <span className={direction(rank)}>{rankText}</span>}
      {rankText && scoreText && " · "}
      {scoreText && <span className={direction(change)}>{scoreText}</span>}
    </p>}
  </>
}

export function VideoEvidence({ videos, metrics }: {
  videos?: TopVideo[] | null; metrics?: EvidenceMetrics
}) {
  if (isBlocked(metrics)) return <div className="evidence">
    <p>受 B 站屏蔽影响，无法完整统计当季投稿。此条人工补录至第 10 名，不显示热度。</p>
  </div>
  const { clips, total, ranked } = videoSummary(videos)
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
    </> : metrics && <p className="evidence-empty">{emptyReason(metrics)}</p>}
  </div>
}
