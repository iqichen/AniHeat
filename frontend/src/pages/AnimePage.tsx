import { useEffect } from "react"
import { recent } from "../lib/history"
import { useAnimeDetail } from "../api/anime"
import { LoadError, Skeleton } from "../ui/Skeleton"
import { forecastLabels } from "../features/kizashi/forecast"
import { CurvePanel } from "../features/kizashi/CurvePanel"
import { ExportCard } from "../features/kizashi/ExportCard"
import { ProfileHeader } from "../features/profile/ProfileHeader"
import { useAura } from "../features/stage/AuraBackdrop"
import { Credits, Histories, Platforms } from "../features/profile/ProfileSections"
import { VideoEvidence } from "../features/ranking/VideoEvidence"
import "../styles/profile.css"

export default function AnimePage({ id, back }: { id: string; back: () => void }) {
  const profile = useAnimeDetail(Number(id))
  const data = profile.data
  useAura(data?.anime.coverUrl ?? null)
  useEffect(() => {
    if (data?.anime) recent.add(data.anime)
  }, [data?.anime])
  if (!Number.isSafeInteger(Number(id)) || Number(id) <= 0) return <p className="empty">无效的作品编号</p>
  if (!data) return profile.error ? <LoadError error={profile.error} retry={profile.refetch} /> : <Skeleton stage />
  const { anime, curve, series, topVideos } = data
  const forecast = data.forecastState
  return <article className="profile">
    <ProfileHeader data={data} back={back} />
    {forecast !== "ready" && (!curve || (forecast !== "announced" && forecast !== "completed")) ?
      <a className="stage-observe" href="#/sequel">{forecastLabels[forecast]} · 续作观测 →</a> :
      (curve || series?.day.length) ? <section className="forecast-block">
      <div className="model-label">KIZASHI <span>{curve?.asOf}</span></div>
      <h2>续作预测</h2>
      <CurvePanel bgmId={anime.bgmId} curve={curve} series={series}
        footer={resolved => <ExportCard data={data} series={resolved} />} />
    </section> : null}
    {!!topVideos.length && <section>
      <h2>热度来源</h2>
      <small>基于 B 站投稿视频热度统计{data.heatHistory.at(-1)?.season && " · " + data.heatHistory.at(-1)?.season}</small>
      <VideoEvidence videos={topVideos} />
    </section>}
    <Platforms data={data} />
    <Credits data={data} />
    <Histories data={data} />
  </article>
}
