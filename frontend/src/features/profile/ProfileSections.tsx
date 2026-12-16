import type { Detail, RecordRow } from "../../api/types"
import { formatHeat, formatHeatScore, formatNumber, formatSeason, formatTitle } from "../../lib/format"
import { animeLink } from "../../lib/router"
import { useCharacter } from "../character/CharacterProvider"
import { query } from "../../api/http"

export function Platforms({ data }: { data: Detail }) {
  const a = data.anime
  const parts = [
    ["想看", a.bgmWish, "#b9a5ff"], ["在看", a.bgmDoing, "#81b6e9"],
    ["看过", a.bgmCollect, "#79e8d1"], ["搁置", a.bgmOnHold, "#edc891"],
    ["抛弃", a.bgmDropped, "#fb8799"]
  ] as const
  const total = parts.reduce((sum, [, n]) => sum + (n ?? 0), 0)
  const counts = [
    ["AniList 人气", a.anilistPopularity], ["AniList 收藏", a.anilistFavourites],
    ["MAL 成员", a.malMembers], ["Pixiv 插画", data.ip?.pixivIllusts ?? a.pixivIllusts],
    ["B 站热度", data.ip?.biliHeat ?? a.biliHeat]
  ] as const
  if (!total && !counts.some(([, n]) => n != null)) return null
  return <section>
    <h2>跨平台表现</h2>
    {total > 0 && <>
      <p className="collection-title">Bangumi 收藏分布 <small>{formatNumber(total)} 人</small></p>
      <div className="distribution" aria-hidden="true">{parts.map(([label, n, color]) =>
        <i key={label} style={{ width: ((n ?? 0) / total * 100) + "%", background: color }} />)}</div>
      <dl className="distribution-key">{parts.map(([label, n, color]) => n != null &&
        <div key={label}><dt style={{ color }}>{label}</dt><dd>{formatHeat(n)}</dd></div>)}</dl>
    </>}
    {counts.map(([label, n]) => n != null &&
      <div className="platform" key={label}><span>{label}</span><b>{formatNumber(n)}</b></div>)}
  </section>
}

export function Credits({ data }: { data: Detail }) {
  const { sourceWork: work, producers } = data
  const progress = [
    work?.volumes != null && work.volumes + " 卷",
    work?.chapters != null && work.chapters + " 话",
    work?.adaptedVolume != null && work.adaptedVolume !== "" && "已改编至第 " + work.adaptedVolume + " 卷"
  ].filter(Boolean).join(" · ")
  const director = data.anime.director?.trim()
  const slot = data.anime.broadcastSlot?.trim()
  if (!director && !slot && !work?.title && !progress && !producers?.length) return null
  return <section>
    <h2>制作与播出</h2>
    {director && <div className="platform"><span>监督</span><b>{director}</b></div>}
    {slot && <div className="platform"><span>播出时段</span><b>{slot}</b></div>}
    {(work?.title || progress) && <h3>原作进度</h3>}
    {work?.title && <strong>{work.title}</strong>}
    {progress && <p>{progress}</p>}
    {!!producers?.length && <>
      <h3>制作委员会</h3>
      <div className="credit-tags">{producers.map(({ name, role }, i) =>
        <span key={i}>{name}{role && role !== "producer" && " · " + role}</span>)}</div>
    </>}
  </section>
}

function History({ label, rows, board }: { label: string; rows: RecordRow[]; board?: boolean }) {
  const openCharacter = useCharacter()
  if (!rows.length) return null
  return <section><h2>{label}</h2>
    {rows.map((row, i) => {
      const season = row.bestSeason || row.season
      const rank = row.bestRank ?? row.rank
      const type = row.gender === "M" ? "male" : row.gender === "F" ? "female" : "anime"
      const href = board && season ? query("#/board", { season, type, q: row.charRaw || row.titleRaw }) :
        row.bgmId ? animeLink(row.bgmId) : undefined
      const content = <>
        {rank != null && <b>#{rank}</b>}
        <div><strong>{formatTitle(row)}</strong>
          {season && <small>{formatSeason(season)}{row.bestSeason && " · 最佳排名"}</small>}</div>
        {row.score != null && <span>{formatHeatScore(row.score)}</span>}
      </>
      return row.charId ? <button className="history-row" key={i} aria-haspopup="dialog"
        onClick={() => openCharacter(row, season ?? undefined)}>{content}</button> :
        <a className="history-row" key={i} href={href}>{content}</a>
    })}
  </section>
}

export function Histories({ data }: { data: Detail }) {
  return <>
    <History label="历季热度" rows={[...data.heatHistory].reverse()} board />
    <History label="上榜角色" rows={data.characterRanks} board />
    <History label="同 IP 战绩" rows={data.ipHistory.filter(r => r.animeId !== data.anime.animeId).reverse()} />
    <History label="同季对手" rows={data.peers} />
  </>
}
