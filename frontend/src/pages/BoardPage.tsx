import { useState } from "react"
import { ArrowLeft, Search } from "lucide-react"
import { useBoard } from "../api/heat"
import type { Kind } from "../api/types"
import { query } from "../api/http"
import SeasonMenu from "../ui/SeasonMenu"
import { useAura } from "../features/stage/AuraBackdrop"
import { Segmented } from "../ui/Segmented"
import { Skeleton, LoadError } from "../ui/Skeleton"
import { RankingList } from "../features/ranking/TopTen"

type Props = {
  initialQuery?: string
  season: string
  seasons: string[]
  onSeason: (season: string) => void
  kind: Kind
  select: (value: Kind) => void
}

export default function BoardPage({ season, seasons, onSeason, kind, select, initialQuery = "" }: Props) {
  const board = useBoard(season, kind)
  useAura(board.data?.rows[0]?.coverUrl ?? null)
  const [term, setTerm] = useState(initialQuery)
  const keyword = term.trim().toLowerCase()
  const rows = board.data?.rows.filter(row =>
    [row.nameCn, "charRaw" in row ? row.charRaw + " " + row.animeRaw : row.titleRaw]
      .join(" ").toLowerCase().includes(keyword)) ?? []
  return <section className="board-page">
    <header className="board-title">
      <a className="icon" href={query("#/", { season, type: kind })} aria-label="返回热榜"><ArrowLeft /></a>
      <SeasonMenu season={season} seasons={seasons} onSeason={onSeason} align="left" />
      <h1>完整榜单</h1>
    </header>
    <Segmented value={kind} onChange={select} />
    <label className="searchbox"><Search size={18} />
      <input type="search" placeholder="在本榜中搜索" aria-label="榜内搜索"
        value={term} onChange={e => setTerm(e.target.value)} />
    </label>
    {board.data ? <>
      <p className="source">共 {rows.length} 条<time>{board.data.capturedAt.slice(0, 10)}</time></p>
      {rows.length ? <RankingList season={season} key={kind + season} rows={rows} /> :
        <p className="empty">{keyword ? "没有匹配的作品或角色" : "本季暂无该榜单数据"}</p>}
    </> : board.error ? <LoadError error={board.error} retry={board.refetch} /> : <Skeleton />}
  </section>
}
