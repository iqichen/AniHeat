import { formatSeason, formatTitle } from "../lib/format"
import { useEffect } from "react"
import { Activity, BookOpen, Building2, Flame, Star, type LucideIcon } from "lucide-react"
import type { Detail, Period } from "../api/types"
import { recent } from "../lib/history"
import { useAnimeDetail } from "../api/anime"
import { ApiError } from "../api/http"
import { LoadError, Skeleton } from "../ui/Skeleton"
import { forecastLabels } from "../features/kizashi/forecast"
import { CurvePanel } from "../features/kizashi/CurvePanel"
import { ProfileHeader } from "../features/profile/ProfileHeader"
import { useAura } from "../features/stage/AuraBackdrop"
import { Characters, Credits, Histories, Peers, Platforms } from "../features/profile/ProfileSections"
import { VideoEvidence } from "../features/ranking/VideoEvidence"
import "../styles/profile.css"

function PredictionSignals({ data }: { data: Detail }) {
  const { anime, sourceWork, heatHistory, producers } = data
  const signals: [LucideIcon, string][] = []
  const volumes = sourceWork?.volumes
  const adapted = String(sourceWork?.adaptedVolume ?? "").trim()
  if (anime.sourceType === "ORIGINAL") signals.push([BookOpen, "原创动画"])
  else if (volumes != null && volumes > 0) {
    signals.push([BookOpen, adapted ? `已改编至第 ${adapted} 卷 · 共 ${volumes} 卷` : `原作共 ${volumes} 卷`])
  }

  let bestPct = -1
  let bestRank = Infinity
  for (const { historyPct, rank } of heatHistory) {
    if (historyPct != null && historyPct >= 0 && historyPct <= 1) bestPct = Math.max(bestPct, historyPct)
    if (rank != null && rank > 0) bestRank = Math.min(bestRank, rank)
  }
  if (bestPct >= 0) {
    const top = Math.max(1, Math.ceil(100 - bestPct * 100))
    signals.push([Flame, `历史热度前 ${top}%`])
  } else if (Number.isFinite(bestRank)) signals.push([Flame, `当季热度 #${bestRank}`])

  const names = [...new Set(producers?.map(p => p.name.trim()).filter(Boolean))].slice(0, 2)
  if (names.length) signals.push([Building2, "出品 " + names.join(" · ")])
  const scores = []
  if (anime.bgmScore != null && anime.bgmScore > 0) scores.push("Bangumi " + anime.bgmScore.toFixed(1))
  if (anime.malScore != null && anime.malScore > 0) scores.push("MAL " + anime.malScore.toFixed(1))
  if (scores.length) signals.push([Star, scores.join(" / ")])

  if (!signals.length) return null
  return <div className="prediction-signals" role="group" aria-label="预测依据">
    {signals.map(([Icon, label]) => <span key={label}><Icon size={14} aria-hidden />{label}</span>)}
  </div>
}

export default function AnimePage({ id, back, season, period }: {
  id: string; back: () => void; season: string; period: Period
}) {
  const bgmId = Number(id)
  const profile = useAnimeDetail(bgmId, true, season, period)
  const data = profile.data
  useAura(data?.anime.coverUrl ?? null)
  useEffect(() => {
    if (!data?.anime) return
    document.title = `${formatTitle(data.anime)} · AniHeat`
    recent.add(data.anime)
  }, [data?.anime])
  const invalid = !Number.isSafeInteger(bgmId) || bgmId <= 0
  const missing = profile.error instanceof ApiError && profile.error.status === 404
  if (invalid || missing) return <div className="empty" role="alert">
    <strong>{invalid ? "无效的作品编号" : "未找到该作品"}</strong>
    <button className="action-quiet" onClick={back}>返回上一页</button>
    <a className="link" href="#/">返回热榜</a>
  </div>
  if (!data) return profile.error ? <LoadError error={profile.error} retry={profile.refetch} /> : <Skeleton variant="profile" />
  const { anime, curve, series, topVideos } = data
  const board = data.boardEntry
  const evidenceLabel = board?.period === "weekly" ? "周榜 · 截至 " + board.capturedAt.slice(0, 10)
    : board && formatSeason(board.season) + "季榜"
  const version = typeof curve?.modelVersion === "string" ? curve.modelVersion.match(/^v?(\d+\.\d+(?:\.\d+)?)/i)?.[1] : null
  const forecast = data.forecastState
  return <article className="profile">
    <ProfileHeader data={data} back={back} />
    {forecast === "computing" ?
      <p className="stage-observe" role="status">{forecastLabels[forecast]} · 将自动刷新</p> :
      forecast !== "ready" && (!curve || (forecast !== "announced" && forecast !== "completed")) ?
      <a className="stage-observe" href="#/sequel">{forecastLabels[forecast]} · 浏览其他作品的续作预测 →</a> :
      (curve || series) ? <section>
      <div className="model-label"><Activity size={17} strokeWidth={2.4} /> KIZASHI{version && " " + version}
        {curve?.asOf && <span>{curve.asOf} 更新</span>}
      </div>
      <h2>续作预测</h2>
      <CurvePanel bgmId={anime.bgmId} curve={curve} series={series}>
        <PredictionSignals data={data} />
      </CurvePanel>
    </section> : null}
    {Array.isArray(topVideos) && topVideos.length > 0 && <section>
      <h2>B 站热度明细{evidenceLabel && " · " + evidenceLabel}</h2>
      <VideoEvidence videos={topVideos} />
    </section>}
    <Characters rows={data.characterRanks} period={period} />
    <Peers data={data} />
    <div className="profile-more">
      <Platforms data={data} />
      <Credits data={data} />
      <Histories data={data} />
    </div>
  </article>
}
