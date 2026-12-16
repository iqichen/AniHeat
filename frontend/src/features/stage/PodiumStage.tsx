import type { Period, StageAnime, StageCharacter } from "../../api/types"
import { formatTitle } from "../../lib/format"
import { animeLink } from "../../lib/router"
import { useCharacter } from "../character/CharacterProvider"
import { Cover } from "../../ui/Cover"

export type StageRow = StageAnime | StageCharacter

export function stageRowKey(row: StageRow) {
  return "charRaw" in row ? `c:${row.charId ?? row.rank}:${row.rank}` : `a:${row.animeId ?? row.rank}:${row.rank}`
}

type Props = {
  rows: StageRow[]
  period: Period
  season: string
  label?: string
  priority?: boolean
  activeRank?: number | null
  onSelectRank?: (rank: number) => void
}

export function PodiumStage({ rows, season, period, label = "热度前三", priority = false, activeRank = null, onSelectRank }: Props) {
  const openCharacter = useCharacter()
  const first = rows[0]
  if (!first) return null
  const second = rows[1]
  const third = rows[2]

  const order = [second, first, third].filter((r): r is StageRow => Boolean(r))

  return <section className="podium-section" aria-label={label}>
    <div className={"podium-grid" + (order.length < 3 ? " podium-short" : "")}>
      {order.map(row => {
        const isFirst = row.rank === 1
        const isActive = activeRank === row.rank
        const title = formatTitle(row)
        const isChar = "charRaw" in row && Boolean(row.charId)
        const href = !isChar && row.bgmId ? animeLink(row.bgmId) : undefined
        const Target = isChar || (!href && !isActive) ? "button" : href ? "a" : "div"
        return <Target key={stageRowKey(row)} href={href}
          className={`podium-col rank-${row.rank}`}
          data-active={isActive || undefined}
          aria-haspopup={isChar && isActive ? "dialog" : undefined}
          aria-label={`第 ${row.rank} 名 ${title}`}
          onClick={e => {
            if (onSelectRank && !isActive) {
              e.preventDefault()
              onSelectRank(row.rank)
              return
            }
            if (isChar) {
              e.preventDefault()
              openCharacter(row, season, period)
            }
          }}>
          <div className="podium-art-wrap">
            <span className={`podium-num medal-${row.rank}`} aria-hidden="true">{row.rank}</span>
            <div className="podium-art">
              <Cover url={row.coverUrl} priority={priority && isFirst} />
            </div>
          </div>
        </Target>
      })}
    </div>
  </section>
}
