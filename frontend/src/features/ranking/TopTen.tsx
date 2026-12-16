import { useId, useState } from "react"
import { ChevronDown } from "lucide-react"
import type { StageAnime, StageCharacter, BoardRow, CharRow } from "../../api/types"
import { formatHeatScore, formatNumber, formatTitle } from "../../lib/format"
import { animeLink } from "../../lib/router"
import { useCharacter } from "../character/CharacterProvider"
import { Cover } from "../../ui/Cover"
import { VideoEvidence } from "./VideoEvidence"

type Row = StageAnime | StageCharacter | BoardRow | CharRow

export function Delta({ value, isNew = false }: { value: number | null; isNew?: boolean }) {
  if (value != null && Number.isFinite(value) && value !== 0) {
    return <small className={"delta " + (value > 0 ? "rise" : "fall")}>
      {(value > 0 ? "↑ " : "↓ ") + Math.abs(value)}
    </small>
  }
  if (isNew) return <small className="delta new">NEW</small>
  return null
}

function RankRow({ row, season }: { row: Row; season: string }) {
  const openCharacter = useCharacter()
  const [open, setOpen] = useState(false)
  const id = useId()
  const title = formatTitle(row)
  const character = "charRaw" in row
  const content = <>
    <b className="position">{String(row.rank).padStart(2, "0")}</b>
    <Cover url={row.coverUrl} />
    <div className="rank-name">
      <strong>{title}</strong>
      <small>{character ? row.animeRaw : formatNumber(row.videoCount) + " 条投稿"}</small>
    </div>
    <div className="rank-score"><strong>{formatHeatScore(row.score)}</strong><Delta value={row.rankDelta} isNew={"flags" in row && row.flags.includes("NEW")} /></div>
  </>
  return <li>
    <div className="rank-line">
      {character && row.charId ?
        <button className="rank-target" aria-haspopup="dialog" onClick={() => openCharacter(row, season)}>{content}</button> :
        <a className="rank-target" href={row.bgmId ? animeLink(row.bgmId) : undefined}>{content}</a>}
      <button className="icon" aria-expanded={open} aria-controls={id}
        aria-label={(open ? "收起" : "展开") + title + "的热度详情"} onClick={() => setOpen(!open)}>
        <ChevronDown size={17} />
      </button>
    </div>
    <div className="fold" id={id} inert={!open} data-open={open}>
      <div><VideoEvidence videos={row.topVideos} metrics={row} /></div>
    </div>
  </li>
}

export function RankingList({ rows, season }: { rows: Row[]; season: string }) {
  return <ol className="ranking">
    {rows.map(row => <RankRow season={season} row={row} key={row.rank + ":" + ("charId" in row ? row.charId : row.animeId)} />)}
  </ol>
}

export function TopTen({ rows, source, capturedAt, season }: { rows: Row[]; season: string; source: string; capturedAt: string }) {
  return <section className="top-ten">
    <h2>季度热度 <em>TOP {rows.length}</em></h2>
    <p className="source">{source}<time dateTime={capturedAt}>{capturedAt.slice(0, 10)}</time></p>
    <RankingList season={season} rows={rows} />
  </section>
}
