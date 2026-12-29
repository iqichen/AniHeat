import { useId, useState } from "react"
import { ChevronDown } from "lucide-react"
import type { Period, BoardRow, CharRow } from "../../api/types"
import { formatHeatScore, formatNumber, formatTitle } from "../../lib/format"
import { animeLink, useEntryState } from "../../lib/router"
import { useCharacter } from "../character/CharacterProvider"
import { Cover } from "../../ui/Cover"
import { VideoEvidence } from "./VideoEvidence"
import { isBlocked } from "./evidence"

type Row = BoardRow | CharRow

export function Delta({ value, isNew = false }: { value: number | null; isNew?: boolean }) {
  if (value != null && Number.isFinite(value) && value !== 0) {
    return <small className={"delta " + (value > 0 ? "rise" : "fall")}>
      {(value > 0 ? "↑ " : "↓ ") + Math.abs(value)}
    </small>
  }
  if (isNew) return <small className="delta new">新上榜</small>
  return null
}

function RankRow({ row, season, period }: { row: Row; season: string; period: Period }) {
  const openCharacter = useCharacter()
  const character = "charRaw" in row
  const blocked = isBlocked(row)
  const key = character ? "char:" + row.charId : "anime:" + row.animeId
  const [open, setOpen] = useEntryState(["rank", season, period, key, row.rank].join(":"), false)
  const [mounted, setMounted] = useState(open)
  const id = useId()
  const title = formatTitle(row)
  const label = character && row.animeRaw ? title + "（" + row.animeRaw + "）" : title
  const content = <>
    <b className="position">{String(row.rank).padStart(2, "0")}</b>
    <Cover url={row.coverUrl} />
    <div className="rank-name">
      <strong title={title}>{title}</strong>
      <small title={character ? row.animeRaw : undefined}>{character ? row.animeRaw || "所属作品未知" : blocked ? "人工补录" : formatNumber(row.videoCount) + " 条投稿"}</small>
    </div>
    <div className="rank-score">{blocked ? <span className="blocked-label">B站屏蔽</span> : <strong>{formatHeatScore(row.score)}</strong>}{period === "weekly" && <Delta value={row.rankDelta} isNew={Array.isArray(row.flags) && row.flags.includes("NEW")} />}</div>
  </>
  return <li data-rank={row.rank} value={row.rank}>
    <div className="rank-line">
      {character && row.charId ?
        <button className="rank-target" aria-haspopup="dialog" onClick={() => openCharacter(row, season, period)}>{content}</button> :
        <a className="rank-target" href={row.bgmId ? animeLink(row.bgmId, season, period) : undefined}>{content}</a>}
      <button type="button" className="icon rank-toggle" aria-expanded={open} aria-controls={id}
        aria-label={(open ? "收起" : "展开") + label + "的 B 站热度明细"} onClick={() => { setMounted(true); setOpen(!open) }}>
        <span>{open ? "收起" : "明细"}</span><ChevronDown size={15} aria-hidden />
      </button>
    </div>
    <div className="fold" id={id} inert={!open} data-open={open}>
      <div>{(mounted || open) && <VideoEvidence videos={row.topVideos} metrics={row} period={period} />}</div>
    </div>
  </li>
}

export function RankingList({ rows, season, period }: { rows: Row[]; season: string; period: Period }) {
  return <ol className="ranking">
    {rows.map(row => <RankRow period={period} season={season} row={row} key={row.rank + ":" + ("charId" in row ? row.charId : row.animeId)} />)}
  </ol>
}
