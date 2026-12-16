import { useState } from "react"
import { ArrowLeft, Heart } from "lucide-react"
import type { Detail } from "../../api/types"
import { formatHeatScore, formatNumber, formatTitle } from "../../lib/format"
import { favorites } from "../../lib/history"
import { Cover } from "../../ui/Cover"
import { AuraBackdrop } from "../stage/AuraBackdrop"
import { prediction } from "../kizashi/forecast"

export function ProfileHeader({ data, back }: { data: Detail; back: () => void }) {
  const { anime, curve, sourceWork, heatHistory } = data
  const saved = favorites.useItems().some(f => f.bgmId === anime.bgmId)
  const [failed, setFailed] = useState(false)
  const title = formatTitle(anime)
  const ranked = heatHistory.filter(r => r.score != null)
  const best = ranked.filter(r => r.season === anime.season).sort((a, b) => b.score! - a.score!)[0] ?? ranked.at(-1)
  const stats = [
    best && [best.season === anime.season ? "季度热度" : "最近热度", formatHeatScore(best.score), best.rank ? "#" + best.rank : ""],
    anime.bgmScore != null && ["Bangumi", formatNumber(anime.bgmScore)],
    anime.malScore != null && ["MAL", formatNumber(anime.malScore)],
    curve && data.forecastState === "ready" && ["剩余概率", prediction(curve, "pRemain")]
  ].filter((s): s is string[] => !!s)
  function toggle() {
    const ok = saved && anime.bgmId ? favorites.remove(anime.bgmId) : favorites.add(anime)
    setFailed(!ok)
  }
  return <>
    <AuraBackdrop url={anime.coverUrl ?? null} />
    <div className="profile-actions">
      <button onClick={back}><ArrowLeft size={17} />返回</button>
      {anime.bgmId && <button aria-pressed={saved} onClick={toggle}>
        <Heart size={17} fill={saved ? "currentColor" : "none"} />{saved ? "已收藏" : "收藏"}
      </button>}
    </div>
    {failed && <p role="alert">无法写入本地收藏，请检查浏览器存储权限。</p>}
    <div className="profile-hero">
      <Cover large priority url={anime.coverUrl} />
      <div>
        <h1>{title}</h1>
        {anime.nameJp && anime.nameJp !== title && <small>{anime.nameJp}</small>}
        <p>{[anime.studio, anime.startDate && anime.startDate + " 首播"].filter(Boolean).join(" · ")}</p>
        <div className="credit-tags">
          {[sourceWork?.sourceType || anime.sourceType, sourceWork?.status].map((v, i) =>
            v && <span key={i}>{v}</span>)}
        </div>
      </div>
    </div>
    {!!stats.length && <dl className="profile-stats">{stats.map(([label, value, rank]) =>
      <div key={label}><dt>{label}</dt><dd>{value}</dd>{rank && <small>{rank}</small>}</div>)}</dl>}
  </>
}
