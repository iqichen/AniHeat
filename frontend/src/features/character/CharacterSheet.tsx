import { useState } from "react"
import { ArrowRight, ChevronRight } from "lucide-react"
import { useTrend } from "../../api/heat"
import { query } from "../../api/http"
import type { RecordRow } from "../../api/types"
import { formatHeatScore, formatNumber, formatSeason, formatTitle } from "../../lib/format"
import { animeLink } from "../../lib/router"
import BottomSheet from "../../ui/BottomSheet"
import { Cover } from "../../ui/Cover"
import { VideoEvidence } from "../ranking/VideoEvidence"
import type { Target } from "./CharacterProvider"
import "./character.css"

type Point = RecordRow & { season: string; rank: number; score: number }

function Trend({ rows }: { rows: Point[] }) {
  const [metric, setMetric] = useState<"score" | "rank">("score")
  const ranking = metric === "rank"
  const values = rows.map(r => r[metric])
  const min = Math.min(...values), max = Math.max(...values)
  const points = values.map((value, i) => ({
    x: 12 + i * 296 / (rows.length - 1),
    y: max === min ? 45 : 15 + 60 * (ranking ? value - min : max - value) / (max - min)
  }))
  const line = points.map(p => p.x + "," + p.y).join(" ")
  const color = ranking ? "var(--color-gold)" : "var(--color-aura)"
  return <div className="character-chart">
    <div className="character-tabs">
      <strong>历季趋势</strong>
      <button aria-pressed={!ranking} onClick={() => setMetric("score")}>热度</button>
      <button aria-pressed={ranking} onClick={() => setMetric("rank")}>排名</button>
    </div>
    <svg viewBox="0 0 320 96" role="img" aria-label={ranking ? "排名趋势，越靠上排名越高" : "历季热度趋势"}>
      <defs><linearGradient id="trend-fill" x1="0" x2="0" y1="0" y2="1">
        <stop stopColor={color} stopOpacity=".24" /><stop offset="1" stopColor={color} stopOpacity="0" />
      </linearGradient></defs>
      {[15,45,75].map(y => <path key={y} d={"M12 " + y + "h296"} stroke="var(--rim)" strokeDasharray="3 5" />)}
      <polygon points={"12,95 " + line + " 308,95"} fill="url(#trend-fill)" />
      <polyline points={line} fill="none" stroke={color} strokeWidth="2" strokeLinejoin="round" />
      {points.map((p, i) => <circle key={i} cx={p.x} cy={p.y} r={i === points.length - 1 ? 4 : 2.5}
        fill={color}><title>{formatSeason(rows[i].season) + " · " + (ranking ? "#" : "") + formatNumber(values[i])}</title></circle>)}
    </svg>
    <small>{formatSeason(rows[0].season)}<span>{formatSeason(rows[rows.length - 1].season)}</span></small>
  </div>
}

export default function CharacterSheet({ target, close }: { target: Target; close: () => void }) {
  const { charId, entry, season, period } = target
  const trend = useTrend({ charId, period: "seasonal" })
  const rows = (Array.isArray(trend.data?.rows) ? trend.data.rows : []).filter((r): r is Point =>
    typeof r?.season === "string" && /^\d{4}-(01|04|07|10)$/.test(r.season) &&
    r.rank != null && Number.isSafeInteger(r.rank) && r.rank > 0 &&
    r.score != null && Number.isFinite(r.score) && r.score >= 0)
  const current = season ? rows.find(r => r.season === season) : rows.at(-1)
  const work = period === "weekly" ? entry : current ?? trend.data?.work ?? entry
  const gender = work.gender ?? entry.gender
  const title = [work.animeRaw, work !== entry && work.nameCn, work !== entry && work.nameJp, entry.animeRaw]
    .find(value => typeof value === "string" && value.trim())
  // Trends always describe seasonal boards. Never substitute their videos for weekly evidence.
  const weekly = period === "weekly"
  const videos = Array.isArray(entry.topVideos) && entry.topVideos.length ? entry.topVideos
    : weekly ? undefined : current?.topVideos
  const bgmId = work.bgmId ?? entry.bgmId
  return <BottomSheet title={formatTitle(entry)} onClose={close} className="character-sheet">
    <div className="character-intro">
      <Cover url={work.coverUrl ?? entry.coverUrl} />
      <div>
        <small>{gender === "M" ? "男角色" : gender === "F" ? "女角色" : "角色"} · #{charId}</small>
        {title && <strong>{title}</strong>}
        {!!rows.length && <div>最高 <b>#{Math.min(...rows.map(r => r.rank))}</b>
          上榜 <b>{new Set(rows.map(r => r.season)).size} 季</b></div>}
      </div>
    </div>
    {trend.isPending ? <p className="empty" role="status">正在加载…</p> :
      trend.error ? <p role="alert">加载失败 <button className="action-quiet" onClick={() => trend.refetch()}>重试</button></p> :
      !rows.length ? <p className="empty">暂无季度上榜记录</p> :
      rows.length > 1 ? <Trend rows={rows} /> : <small>仅上榜 1 季，暂无趋势</small>}
    {Array.isArray(videos) && !!videos.length && <div className="character-videos">
      <small>{weekly ? "近 7 天 · B 站投稿" : formatSeason(season ?? current?.season ?? "") + " · B 站热度明细"}</small>
      <VideoEvidence videos={videos} />
    </div>}
    {!!rows.length && <h3>历季上榜记录</h3>}
    {rows.slice().reverse().map(r => {
      const type = r.gender === "M" ? "male" : r.gender === "F" ? "female" : null
      const content = <><b>#{r.rank}</b><span>{formatSeason(r.season)}<small>{typeof r.animeRaw === "string" && r.animeRaw}</small></span>
        {formatHeatScore(r.score)}</>
      return type ? <a className="character-season" key={r.season} onClick={close}
        href={query("#/board", { season: r.season, type })}>{content}<ChevronRight size={15} /></a>
        : <div key={r.season} className="character-season">{content}</div>
    })}
    {bgmId != null && Number.isSafeInteger(bgmId) && bgmId > 0 && <a className="sheet-link" onClick={close} href={animeLink(bgmId)}>
      查看番剧详情 <ArrowRight size={16} />
    </a>}
  </BottomSheet>
}
