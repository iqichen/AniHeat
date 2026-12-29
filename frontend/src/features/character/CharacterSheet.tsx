import { useEffect, useRef, useState } from "react"
import { ArrowRight, ChevronRight } from "lucide-react"
import { useTrend } from "../../api/heat"
import type { RecordRow } from "../../api/types"
import { formatHeat, formatHeatScore, formatSeason, formatTitle } from "../../lib/format"
import { animeLink } from "../../lib/router"
import BottomSheet from "../../ui/BottomSheet"
import { Cover } from "../../ui/Cover"
import { VideoEvidence } from "../ranking/VideoEvidence"
import { isBlocked } from "../ranking/evidence"
import type { Target } from "./CharacterProvider"
import "./character.css"

type Point = RecordRow & { season: string; rank: number; score: number | null }

function trendAxis(values: number[], ranking: boolean) {
  const min = ranking ? Math.min(...values) : 0
  const max = Math.max(...values)
  // Round outwards to 2–4 intervals, keeping even a flat series readable.
  const unit = 10 ** Math.floor(Math.log10(Math.max(1, (max - min) / 4)))
  // Rounding the lower bound down can require one extra step size.
  for (const factor of [1, 2, 2.5, 5, 10, 20]) {
    const step = unit * factor
    if (!Number.isInteger(step)) continue
    const start = Math.max(ranking ? 1 : 0, Math.floor(min / step) * step)
    const next = Math.floor(start / step) * step + step
    const count = Math.max(2, 1 + Math.ceil((max - next) / step))
    if (count > 4) continue
    const ticks = [start, ...Array.from({ length: count }, (_, i) => next + i * step)]
    return ranking ? ticks : ticks.reverse()
  }
  throw new Error("Invalid trend range")
}

function Trend({ rows, active, setSelected }: {
  rows: Point[]; active: number; setSelected: (season: string) => void
}) {
  const [metric, setMetric] = useState<"rank" | "score">("rank")
  const [showReading, setShowReading] = useState(false)
  const timeout = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(timeout.current), [])
  function revealReading(held = false) {
    window.clearTimeout(timeout.current)
    setShowReading(true)
    if (!held) timeout.current = window.setTimeout(() => setShowReading(false), 2200)
  }
  const row = rows[active]
  const canPlotScores = rows.every(r => r.score != null)
  const ranking = !canPlotScores || metric === "rank"
  const reading = ranking ? `第 ${row.rank} 名` : `热度 ${formatHeatScore(row.score)}`
  const values = rows.map(r => ranking ? r.rank : Math.round(r.score!))
  const ticks = trendAxis(values, ranking)
  const labels = ticks.map(t => ranking ? "#" + t : formatHeat(t))
  const leftEdge = Math.max(...labels.map(label => label.length)) * 7 + 18
  const step = (310 - leftEdge) / (rows.length - 1)
  const yAt = (value: number) => 12 + 92 * (value - ticks[0]) / (ticks[ticks.length - 1] - ticks[0])
  function selectAt(svg: SVGSVGElement, clientX: number) {
    const { left, width } = svg.getBoundingClientRect()
    const nearest = Math.round(((clientX - left) * 320 / width - leftEdge) / step)
    setSelected(rows[Math.max(0, Math.min(rows.length - 1, nearest))].season)
  }
  const points = values.map((value, i) => ({ x: leftEdge + i * step, y: yAt(value) }))
  const selectedPoint = points[active]
  const line = points.map(p => p.x + "," + p.y).join(" ")
  const color = ranking ? "var(--color-gold)" : "var(--color-aura)"
  return <div className="character-chart">
    <div className="character-tabs">
      <strong>历季趋势</strong>
      <button aria-pressed={ranking} onClick={() => { setMetric("rank"); revealReading() }}>排名</button>
      {canPlotScores && <button aria-pressed={!ranking} onClick={() => { setMetric("score"); revealReading() }}>热度</button>}
    </div>
    <div className="character-plot">
      {showReading && <div className="character-reading" style={{
        left: `clamp(20%, ${selectedPoint.x / 320 * 100}%, 80%)`,
        top: `${selectedPoint.y / 120 * 100}%`,
        transform: selectedPoint.y > 58 ? "translate(-50%, calc(-100% - 10px))" : "translate(-50%, 10px)"
      }}><b style={{ color }}>{ranking ? row.rank : formatHeatScore(row.score)}</b></div>}
      <svg viewBox="0 0 320 120" role="slider" tabIndex={0}
        aria-label={ranking ? "历季排名趋势" : "历季热度趋势"}
        aria-valuemin={1} aria-valuemax={rows.length} aria-valuenow={active + 1}
        aria-valuetext={formatSeason(row.season) + " · " + reading}
        onPointerDown={e => {
          if (!e.isPrimary || e.button !== 0) return
          e.currentTarget.setPointerCapture(e.pointerId)
          revealReading(true)
          selectAt(e.currentTarget, e.clientX)
        }}
        onLostPointerCapture={() => revealReading()}
        onPointerMove={e => {
          if (e.isPrimary && e.currentTarget.hasPointerCapture(e.pointerId)) selectAt(e.currentTarget, e.clientX)
        }}
        onKeyDown={e => {
          const keys: Record<string, number> = {
            ArrowLeft: active - 1, ArrowDown: active - 1, ArrowRight: active + 1, ArrowUp: active + 1,
            Home: 0, End: rows.length - 1
          }
          if (keys[e.key] === undefined) return
          e.preventDefault()
          revealReading()
          setSelected(rows[keys[e.key]]?.season ?? row.season)
        }}>
        <defs><linearGradient id="trend-fill" x1="0" x2="0" y1="0" y2="1">
          <stop stopColor={color} stopOpacity=".24" /><stop offset="1" stopColor={color} stopOpacity="0" />
        </linearGradient></defs>
        {ticks.map((tick, i) => <g key={tick} transform={`translate(0 ${yAt(tick)})`}>
          <text x={leftEdge - 11} textAnchor="end" dy=".35em" fontSize="11" fill="var(--color-muted)">{labels[i]}</text>
          <path d={`M${leftEdge} 0H310`} stroke="var(--rim)" strokeDasharray="3 5" />
        </g>)}
        <polygon points={`${leftEdge},115 ${line} 310,115`} fill="url(#trend-fill)" />
        <path d={`M${selectedPoint.x} 3V113 M${leftEdge} ${selectedPoint.y}H${selectedPoint.x}`}
          stroke={color} opacity=".62" strokeDasharray="3 3" />
        <polyline points={line} fill="none" stroke={color} strokeWidth="2" strokeLinejoin="round" />
        {points.map((p, i) => <circle key={rows[i].season} cx={p.x} cy={p.y} r={i === active ? 4.5 : 2.5}
          fill={color} stroke={color} strokeOpacity=".22" strokeWidth={i === active ? 6 : 0} />)}
      </svg>
    </div>
    <small style={{ paddingLeft: `${(leftEdge - 10) / 320 * 100}%` }}>{formatSeason(rows[0].season)}<span>{formatSeason(rows[rows.length - 1].season)}</span></small>
  </div>
}

export default function CharacterSheet({ target, close }: { target: Target; close: () => void }) {
  const { charId, entry, season, period } = target
  const [selected, setSelected] = useState<string>()
  const trend = useTrend({ charId, period: "seasonal" })
  const rows = (Array.isArray(trend.data?.rows) ? trend.data.rows : []).filter((r): r is Point =>
    typeof r?.season === "string" && /^\d{4}-(01|04|07|10)$/.test(r.season) &&
    r.rank != null && Number.isSafeInteger(r.rank) && r.rank > 0 &&
    (isBlocked(r) || (r.score != null && Number.isFinite(r.score) && r.score >= 0)))
  const weekly = period === "weekly" && !selected
  const index = rows.findIndex(r => r.season === (selected ?? season))
  const active = index < 0 ? rows.length - 1 : index
  const current = rows[active]
  const work = weekly ? entry : current ?? trend.data?.work ?? entry
  const sameSeason = !current || current.season === season
  const gender = work.gender ?? entry.gender
  const title = [work.animeRaw, work !== entry && work.nameCn, work !== entry && work.nameJp, sameSeason && entry.animeRaw]
    .find(value => typeof value === "string" && value.trim())
  // Trends always describe seasonal boards. Never substitute their videos for weekly evidence.
  const videos = weekly || (period === "seasonal" && sameSeason && entry.topVideos?.length)
    ? entry.topVideos : current?.topVideos
  const rank = weekly ? entry.rank : current?.rank ?? entry.rank
  const bgmId = work.bgmId ?? (sameSeason ? entry.bgmId : undefined)
  return <BottomSheet title={formatTitle(entry)} onClose={close} className="character-sheet">
    <div className="character-intro">
      <Cover url={entry.coverUrl ?? work.coverUrl} />
      <div>
        <small>{gender === "M" ? "男角色" : gender === "F" ? "女角色" : "角色"}
          {rank != null && ` · ${weekly ? "周榜" : "季榜"}第 ${rank} 名`} · ID {charId}</small>
        {title && <strong>{title}</strong>}
        {!!rows.length && <div>季榜最高 <b>#{Math.min(...rows.map(r => r.rank))}</b>
          上榜 <b>{new Set(rows.map(r => r.season)).size} 季</b></div>}
      </div>
    </div>
    {trend.isPending ? <p className="empty" role="status">正在加载…</p> :
      trend.error ? <p role="alert">加载失败 <button className="action-quiet" onClick={() => trend.refetch()}>重试</button></p> :
      !rows.length ? <p className="empty">暂无季度上榜记录</p> :
      rows.length > 1 ? <Trend key={charId + ":" + season} rows={rows} active={active} setSelected={setSelected} /> : <small>仅上榜 1 季，暂无趋势</small>}
    {Array.isArray(videos) && !!videos.length && <div className="character-videos">
      <small>{weekly ? "周榜 · B 站热度明细" : formatSeason(current?.season ?? season ?? "") + " · B 站热度明细"}</small>
      <VideoEvidence videos={videos} />
    </div>}
    {!!rows.length && <h3>历季上榜记录</h3>}
    {rows.slice().reverse().map(r => {
      const { bgmId } = r
      const content = <><b>#{r.rank}</b><span>{formatSeason(r.season)}<small>{typeof r.animeRaw === "string" && r.animeRaw}</small></span>
        {isBlocked(r) ? <span className="blocked-label">B站屏蔽</span> : formatHeatScore(r.score)}</>
      return bgmId != null && Number.isSafeInteger(bgmId) && bgmId > 0
        ? <a className="character-season" key={r.season} onClick={close} href={animeLink(bgmId, r.season)}>{content}<ChevronRight size={15} /></a>
        : <div key={r.season} className="character-season">{content}</div>
    })}
    {bgmId != null && Number.isSafeInteger(bgmId) && bgmId > 0 && <a className="sheet-link" onClick={close} href={animeLink(bgmId, weekly ? season : current?.season ?? season, weekly ? "weekly" : "seasonal")}>
      查看番剧详情 <ArrowRight size={16} />
    </a>}
  </BottomSheet>
}
