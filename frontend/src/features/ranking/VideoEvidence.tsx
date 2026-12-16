import { ArrowUpRight, Play } from "lucide-react"
import type { TopVideo } from "../../api/types"
import { formatHeat, formatPercent } from "../../lib/format"

type Metrics = { seasonPct: number; historyPct: number; scoreChangePct: number | null }

export function VideoEvidence({ videos, metrics }: { videos: TopVideo[]; metrics?: Metrics }) {
  const change = Number.isFinite(metrics?.scoreChangePct) ? metrics?.scoreChangePct : null
  const clips = Array.isArray(videos) ? videos.filter(v => typeof v?.bvid === "string" && v.bvid.trim()).slice(0, 3) : []
  return <div className="evidence">
    {metrics && <dl className="rank-metrics">
      <div><dt>榜内分位</dt><dd>{formatPercent(metrics.seasonPct)}</dd></div>
      <div><dt>历史分位</dt><dd>{formatPercent(metrics.historyPct)}</dd></div>
      <div><dt>热度涨跌</dt><dd className={!change ? "" : change > 0 ? "rise" : "fall"}>
        {change == null ? "—" : (change > 0 ? "+" : "") + change.toFixed(1) + "%"}
      </dd></div>
    </dl>}
    {!!clips.length && <h3>热度贡献视频 TOP {clips.length}</h3>}
    {clips.map((v, idx) => <a key={v.position} rel="noopener noreferrer" target="_blank"
      href={"https://www.bilibili.com/video/" + encodeURIComponent(v.bvid)}>
      <span className="evidence-num" aria-hidden="true">{idx + 1}</span>
      <div>
        <strong>{v.title || v.bvid}</strong>
        <small><span>UP · {v.author || "未知"}</span><Play size={11} />{formatHeat(v.play)} 播放</small>
      </div>
      <b>贡献 {formatPercent(v.contribPct)}</b><ArrowUpRight size={14} />
    </a>)}
  </div>
}
