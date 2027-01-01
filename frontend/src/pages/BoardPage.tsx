import type { ReactNode } from "react"
import { back, navigate } from "../lib/router"
import { ArrowLeft, Search } from "lucide-react"
import { useBoard } from "../api/heat"
import type { Kind } from "../api/types"
import { query } from "../api/http"
import SeasonMenu, { type SeasonMenuProps } from "../ui/SeasonMenu"
import { useAura } from "../features/stage/AuraBackdrop"
import { Segmented } from "../ui/Segmented"
import { Skeleton, LoadError } from "../ui/Skeleton"
import { RankingList } from "../features/ranking/TopTen"
import { BoardNotes } from "../features/ranking/BoardNotes"

type Props = {
  weekly: boolean
  periodSwitch: ReactNode
  term: string
  menu: SeasonMenuProps
  kind: Kind
  select: (value: Kind) => void
}

export default function BoardPage({ menu, weekly, periodSwitch, kind, select, term }: Props) {
  const { season } = menu
  const board = useBoard(season, kind, weekly ? "weekly" : "seasonal")
  useAura(board.data?.rows[0]?.coverUrl ?? null)
  const home = weekly ? "#/" : query("#/", { season })
  function search(q: string) {
    const params = new URLSearchParams(location.hash.split("?")[1])
    if (q) params.set("q", q)
    else params.delete("q")
    navigate("#/board" + (params.size ? "?" + params : ""), true)
  }
  const keywords = term.normalize("NFKC").toLowerCase().split(/\s+/).filter(Boolean)
  const entries = board.data?.rows ?? []
  const rows = keywords.length ? entries.filter(row => {
    const names = "charRaw" in row ? [row.charRaw, row.animeRaw, row.nameCn] : [row.nameCn, row.titleRaw]
    const text = names.join(" ").normalize("NFKC").toLowerCase()
    return keywords.every(keyword => text.includes(keyword))
  }) : entries
  return <section className="board-page">
    <header className="board-title">
      <a className="icon" href={home} onClick={e => {
        e.preventDefault()
        back(home, path => path === "#/" || /^#\/anime\/\d+$/.test(path))
      }} aria-label="返回"><ArrowLeft /></a>
      <SeasonMenu {...menu} align="left" />
      <h1>完整榜单</h1>
    </header>
    {periodSwitch}
    <Segmented value={kind} onChange={select} />
    <label className="searchbox"><Search size={18} />
      <input type="search" placeholder={kind === "anime" ? "搜索本榜番剧" : "搜索角色或作品，可用空格组合"} aria-label="榜内搜索"
        value={term} onChange={e => search(e.target.value)} />
    </label>
    {board.data ? <>
      <BoardNotes board={board.data} count={rows.length} kind={kind} />
      {rows.length ? <RankingList season={season} period={weekly ? "weekly" : "seasonal"} key={kind + season + weekly} rows={rows} /> :
        <p className="empty" role="status">{keywords.length ? "未找到匹配结果" : weekly ? "该周榜暂无数据" : "本季暂无该榜单数据"}</p>}
    </> : board.error ? <LoadError error={board.error} retry={board.refetch} /> : <Skeleton />}
  </section>
}
