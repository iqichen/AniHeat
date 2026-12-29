import type { ReactNode } from "react"
import { ChevronDown } from "lucide-react"
import { MeterFill } from "../../ui/MeterFill"
import { Cover } from "../../ui/Cover"
import type { Detail, Period, RecordRow } from "../../api/types"
import { formatHeat, formatHeatScore, formatNumber, formatSeason, formatTitle } from "../../lib/format"
import { animeLink } from "../../lib/router"
import { useCharacter } from "../character/CharacterProvider"
import { query } from "../../api/http"
import { isBlocked } from "../ranking/evidence"

export function Characters({ rows, period }: { rows: RecordRow[]; period: Period }) {
  const openCharacter = useCharacter()
  if (!rows.length) return null
  return <section>
    <h2>{period === "weekly" ? "周榜角色" : "季榜角色"}</h2>
    <div className="portrait-strip">
      {rows.map((row, i) => <button key={row.charId ?? "unknown-" + i}
        disabled={!row.charId} aria-haspopup={row.charId ? "dialog" : undefined}
        onClick={() => openCharacter(row, row.bestSeason ?? row.season ?? undefined, period)}>
        <Cover url={row.coverUrl} />
        <strong>{formatTitle(row)}</strong>
        <small>{row.gender === "F" ? "女榜" : row.gender === "M" ? "男榜" : "角色榜"} #{row.bestRank ?? row.rank}</small>
        <b>{row.score === null ? "B站屏蔽" : formatHeatScore(row.score ?? row.bestScore)}</b>
      </button>)}
    </div>
  </section>
}

export function Peers({ data }: { data: Detail }) {
  const { anime, peers, boardEntry } = data
  if (!peers.length) return null
  const current = { ...anime, ...boardEntry }
  const rows = [...peers.filter(r => r.animeId !== anime.animeId).slice(0, 9), current]
    .sort((a, b) => (a.rank ?? Infinity) - (b.rank ?? Infinity))
  const max = Math.max(0, ...rows.map(r => r.score ?? 0))
  return <section>
    <h2>{boardEntry?.period === "weekly" ? "周榜对比" : "同季对比"} {boardEntry &&
      <small>{boardEntry.period === "weekly" ? "截至 " + boardEntry.capturedAt.slice(0, 10) : formatSeason(boardEntry.season)}</small>}</h2>
    <div className="peer-list">{rows.map((row, i) => {
      const active = row === current
      return <a key={row.animeId ?? "unknown-" + i} className="peer-row"
        href={!active && row.bgmId ? animeLink(row.bgmId, boardEntry?.season, boardEntry?.period) : undefined}
        aria-current={active ? "page" : undefined}>
        <span>{row.rank != null ? "#" + row.rank : "—"}</span>
        <Cover url={row.coverUrl} />
        <div>
          <div className="peer-title"><strong>{formatTitle(row)}</strong>{active && <small>当前</small>}</div>
          <b className="peer-score">{isBlocked(row) ? "B站屏蔽" : formatHeatScore(row.score)}</b>
          {row.score != null && max > 0 && <div className="peer-track" aria-hidden="true">
            <MeterFill value={row.score} max={max} />
          </div>}
        </div>
      </a>
    })}</div>
  </section>
}

function Fold({ title, summary, children }: { title: string; summary: string; children: ReactNode }) {
  return <details>
    <summary><strong>{title}</strong><small>{summary}</small><ChevronDown size={16} /></summary>
    <div className="fold-content">{children}</div>
  </details>
}

export function Platforms({ data }: { data: Detail }) {
  const a = data.anime
  const parts = [
    ["想看", a.bgmWish, "var(--color-aura)"], ["在看", a.bgmDoing, "#81b6e9"],
    ["看过", a.bgmCollect, "var(--color-kizashi)"], ["搁置", a.bgmOnHold, "var(--color-gold)"],
    ["抛弃", a.bgmDropped, "var(--color-fall)"]
  ] as const
  const total = parts.reduce((sum, [, n]) => sum + (n ?? 0), 0)
  const counts = [
    ["AniList 人气", a.anilistPopularity], ["AniList 收藏", a.anilistFavourites],
    ["MAL 成员", a.malMembers], ["Pixiv 插画", data.ip?.pixivIllusts ?? a.pixivIllusts],
    ["B 站热度", data.ip?.biliHeat ?? a.biliHeat]
  ] as const
  const count = counts.filter(([, n]) => n != null).length
  if (!total && !count) return null
  const summary = [total && `Bangumi ${formatNumber(total)} 人`, count && `${count} 项指标`].filter(Boolean).join(" · ")
  return <Fold title="跨平台表现" summary={summary}>
    {total > 0 && <>
      <p className="collection-title">Bangumi 收藏分布 <small>{formatNumber(total)} 人</small></p>
      <div className="distribution" aria-hidden="true">{parts.map(([label, n, color]) =>
        <i key={label} style={{ width: ((n ?? 0) / total * 100) + "%", background: color }} />)}</div>
      <dl className="distribution-key">{parts.map(([label, n, color]) => n != null &&
        <div key={label}><dt style={{ color }}>{label}</dt><dd>{formatHeat(n)}</dd></div>)}</dl>
    </>}
    {counts.map(([label, n]) => n != null &&
      <div className="platform" key={label}><span>{label}</span><b>{formatNumber(n)}</b></div>)}
  </Fold>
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
  const summary = producers?.length ? `制作委员会 ${producers.length} 家` :
    progress ? "原作 " + progress : director ? "监督 " + director : slot || work?.title || ""
  return <Fold title="制作与播出" summary={summary}>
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
  </Fold>
}

function History({ label, rows, board }: { label: string; rows: RecordRow[]; board?: boolean }) {
  if (!rows.length) return null
  const count = new Set(rows.map(row => board ? row.season : row.animeId ?? row.titleRaw)).size
  return <Fold title={label} summary={`共 ${count} ${board ? "季" : "部"}`}>
    {rows.map((row, i) => {
      const href = board && row.season ? query("#/board", { season: row.season, type: "anime", q: row.titleRaw }) :
        row.bgmId ? animeLink(row.bgmId, row.season) : undefined
      return <a className="history-row" key={i} href={href}>
        {row.rank != null && <b>#{row.rank}</b>}
        <div><strong>{formatTitle(row)}</strong>
          {row.season && <small>{formatSeason(row.season)}</small>}</div>
        {isBlocked(row) ? <span className="blocked-label">B站屏蔽</span> : row.score != null && <span>{formatHeatScore(row.score)}</span>}
      </a>
    })}
  </Fold>
}

export function Histories({ data }: { data: Detail }) {
  return <>
    <History label="历季热度" rows={[...data.heatHistory].reverse()} board />
    <History label="同 IP 战绩" rows={data.ipHistory.filter(r => r.animeId !== data.anime.animeId).reverse()} />
  </>
}
