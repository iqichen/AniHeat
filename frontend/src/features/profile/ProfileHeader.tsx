import { useState } from "react"
import { ArrowLeft, Heart } from "lucide-react"
import type { Detail } from "../../api/types"
import { formatHeatScore, formatNumber, formatSeason, formatTitle } from "../../lib/format"
import { favorites } from "../../lib/history"
import { Cover } from "../../ui/Cover"
import { isThreeYearModel, prediction } from "../kizashi/forecast"

export function ProfileHeader({ data, back }: { data: Detail; back: () => void }) {
  const { anime, curve, heatHistory } = data
  const saved = favorites.useItems().some(f => f.bgmId === anime.bgmId)
  const [failed, setFailed] = useState(false)
  const title = formatTitle(anime)
  const tags = [...new Set((anime.tags ?? []).map(t => t.trim()).filter(Boolean))].slice(0, 8)
  const primary = [
    anime.startDate && (anime.heatBasis || anime.type === "剧场版") ? `首发 ${anime.startDate}` :
      anime.season ? formatSeason(anime.season) : anime.startDate,
    anime.episodes != null && anime.episodes > 0 && `全 ${anime.episodes} 话`
  ].filter(Boolean).join(" · ")
  const ranked = heatHistory.filter(r => r.score != null || r.flags?.includes("BILI_BLOCKED"))
  const best = ranked.filter(r => r.season === (anime.heatSeason ?? anime.season))
    .sort((a, b) => (b.score ?? -1) - (a.score ?? -1))[0] ?? ranked.at(-1)
  const hasProb = curve?.pRemain != null && data.forecastState === "ready"
  const ratings = [
    anime.bgmScore != null && ["Bangumi", formatNumber(anime.bgmScore)],
    anime.malScore != null && ["MAL", formatNumber(anime.malScore)]
  ].filter((r): r is [string, string] => !!r)
  function toggle() {
    const ok = saved && anime.bgmId ? favorites.remove(anime.bgmId) : favorites.add(anime)
    setFailed(!ok)
  }
  return <>
    <div className="profile-actions">
      <button onClick={back}><ArrowLeft size={17} />返回</button>
      {anime.bgmId && <button aria-pressed={saved} onClick={toggle}>
        <Heart size={17} fill={saved ? "currentColor" : "none"} />{saved ? "已收藏" : "收藏"}
      </button>}
    </div>
    {failed && <p role="alert">收藏更新失败，请检查浏览器存储权限。</p>}
    <div className="profile-hero">
      <Cover large priority url={anime.coverUrl} />
      <div className="profile-hero-info">
        <h1>{title}</h1>
        {anime.nameJp && anime.nameJp !== title && <small>{anime.nameJp}</small>}
        {primary && <p>{primary}</p>}
        {anime.heatBasis === "bili_discussion" && anime.heatDate && <p>B 站集中讨论始于 {anime.heatDate}</p>}
        {anime.heatBasis?.startsWith("yuc_") && anime.heatSeason && anime.heatSource?.startsWith("https://yuc.wiki/") &&
          <p>热度归季 {formatSeason(anime.heatSeason)} · <a className="link" target="_blank" rel="noreferrer"
            href={anime.heatSource}>長門有C ↗</a></p>}
        {!!tags.length && <div className="credit-tags profile-tags">
          {tags.map(tag => <span key={tag}>{tag}</span>)}
        </div>}
      </div>
    </div>
    {(best || hasProb || !!ratings.length) && <div className="profile-metrics">
      {(best || hasProb) && <div className="profile-kpi">
        {best && <div className="kpi-item">
          <div className="kpi-label">
            <span>{best.season === anime.season ? "季度热度" : "最近热度"}</span>
            {best.rank != null && <b className="kpi-rank">#{best.rank}</b>}
          </div>
          {best.score == null ? <span className="blocked-label">B站屏蔽</span> : <strong className="kpi-val">{formatHeatScore(best.score)}</strong>}
        </div>}
        {hasProb && <div className="kpi-item kpi-end">
          <div className="kpi-label"><span>{isThreeYearModel(curve?.modelVersion) ? "未来三年官宣" : "剩余概率"}</span></div>
          <strong className="kpi-val kpi-mint">{prediction(curve, "pRemain")}</strong>
        </div>}
      </div>}
      {!!ratings.length && <div className="profile-ratings">
        {ratings.map(([label, score], i) => <span key={label}>
          {i > 0 && <em aria-hidden="true">·</em>}
          {label} <b><i>★</i> {score}</b>
        </span>)}
      </div>}
    </div>}
  </>
}
