import { useState } from "react"
import { ArrowRight, ChevronRight } from "lucide-react"
import { useTrend } from "../../api/heat"
import { query } from "../../api/http"
import type { RecordRow } from "../../api/types"
import { formatHeatScore, formatSeason, formatTitle } from "../../lib/format"
import { animeLink } from "../../lib/router"
import BottomSheet from "../../ui/BottomSheet"
import { Cover } from "../../ui/Cover"
import { VideoEvidence } from "../ranking/VideoEvidence"
import type { Target } from "./CharacterProvider"
import "./character.css"

type Point = RecordRow & { season: string; rank: number; score: number }

function Trend({ rows, season }: { rows: Point[]; season?: string }) {
  const [metric, setMetric] = useState<"rank" | "score">("rank")
  const [selected, setSelected] = useState(season)
  const index = rows.findIndex(row => row.season === selected)
  const active = index < 0 ? rows.length - 1 : index
  const row = rows[active]
  const ranking = metric === "rank"
  const reading = ranking ? `第 ${row.rank} 名` : `热度 ${formatHeatScore(row.score)}`
  const step = 296 / (rows.length - 1)
  function selectAt(svg: SVGSVGElement, clientX: number) {
    const { left, width } = svg.getBoundingClientRect()
    const nearest = Math.round(((clientX - left) * 320 / width - 12) / step)
    setSelected(rows[Math.max(0, Math.min(rows.length - 1, nearest))].season)
  }
  const values = rows.map(r => r[metric])
  const min = Math.min(...values), max = Math.max(...values)
  const points = values.map((value, i) => ({
    x: 12 + i * step,
    y: max === min ? 45 : 15 + 60 * (ranking ? value - min : max - value) / (max - min)
  }))
  const line = points.map(p => p.x + "," + p.y).join(" ")
  const color = ranking ? "var(--color-gold)" : "var(--color-aura)"
  return <div className="character-chart">
    <div className="character-tabs">
      <strong>历季趋势</strong>
      <button aria-pressed={ranking} onClick={() => setMetric("rank")}>排名</button>
      <button aria-pressed={!ranking} onClick={() => setMetric("score")}>热度</button>
    </div>
    <div className="character-reading">{formatSeason(row.season)} · <b style={{ color }}>{reading}</b></div>
    <svg viewBox="0 0 320 96" role="slider" tabIndex={0}
      aria-label={ranking ? "历季排名趋势" : "历季热度趋势"}
      aria-valuemin={1} aria-valuemax={rows.length} aria-valuenow={active + 1}
      aria-valuetext={formatSeason(row.season) + " · " + reading}
      onPointerDown={e => {
        if (!e.isPrimary || e.button !== 0) return
        e.currentTarget.setPointerCapture(e.pointerId)
        selectAt(e.currentTarget, e.clientX)
      }}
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
        setSelected(rows[keys[e.key]]?.season ?? row.season)
      }}>
      <defs><linearGradient id="trend-fill" x1="0" x2="0" y1="0" y2="1">
        <stop stopColor={color} stopOpacity=".24" /><stop offset="1" stopColor={color} stopOpacity="0" />
      </linearGradient></defs>
      {[15,45,75].map(y => <path key={y} d={"M12 " + y + "h296"} stroke="var(--rim)" strokeDasharray="3 5" />)}
      <polygon points={"12,95 " + line + " 308,95"} fill="url(#trend-fill)" />
      <path d={`M${points[active].x} 3V93`} stroke={color} opacity=".48" strokeDasharray="3 3" />
      <polyline points={line} fill="none" stroke={color} strokeWidth="2" strokeLinejoin="round" />
      {points.map((p, i) => <circle key={rows[i].season} cx={p.x} cy={p.y} r={i === active ? 4.5 : 2.5}
        fill={color} stroke={color} strokeOpacity=".22" strokeWidth={i === active ? 6 : 0} />)}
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
      <Cover url={entry.coverUrl ?? work.coverUrl} />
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
      rows.length > 1 ? <Trend key={charId + ":" + season} rows={rows} season={current?.season} /> : <small>仅上榜 1 季，暂无趋势</small>}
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
