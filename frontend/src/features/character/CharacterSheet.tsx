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
  const color = ranking ? "var(--color-aura)" : "var(--color-kizashi)"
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
  const { charId, entry, season } = target
  const trend = useTrend({ charId })
  const rows = (trend.data?.rows ?? []).filter((r): r is Point =>
    !!r.season && r.rank != null && r.score != null)
  const current = season ? rows.find(r => r.season === season) : rows.at(-1)
  const work = current ?? trend.data?.work ?? entry
  const gender = work.gender ?? entry.gender
  const title = work.animeRaw || (work !== entry ? work.nameCn || work.nameJp : null) || entry.animeRaw
  const videos = entry.topVideos ?? current?.topVideos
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
    {trend.isPending ? <p className="empty" role="status">正在读取角色趋势…</p> :
      trend.error ? <button className="action-quiet" onClick={() => trend.refetch()}>趋势加载失败，点击重试</button> :
      !rows.length ? <p className="empty">尚无季度上榜记录</p> :
      rows.length > 1 ? <Trend rows={rows} /> : <small>目前仅有一季记录</small>}
    {!!videos?.length && <div className="character-videos">
      <small>{formatSeason(season ?? current?.season ?? "")} · B 站投稿</small>
      <VideoEvidence videos={videos} />
    </div>}
    {!!rows.length && <h3>历季上榜记录</h3>}
    {rows.slice().reverse().map(r => <a className="character-season" key={r.season} onClick={close}
      href={query("#/board", { season: r.season, type: r.gender === "M" ? "male" : "female" })}>
      <b>#{r.rank}</b><span>{formatSeason(r.season)}<small>{r.animeRaw}</small></span>
      {formatHeatScore(r.score)}<ChevronRight size={15} />
    </a>)}
    {bgmId && <a className="character-profile" onClick={close} href={animeLink(bgmId)}>
      查看所属番剧档案 <ArrowRight size={16} />
    </a>}
  </BottomSheet>
}
