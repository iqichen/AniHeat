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

type Props = {
  term: string
  menu: SeasonMenuProps
  kind: Kind
  select: (value: Kind) => void
}

export default function BoardPage({ menu, kind, select, term }: Props) {
  const { season, weekly } = menu
  const board = useBoard(season, kind, weekly ? "weekly" : "seasonal")
  useAura(board.data?.rows[0]?.coverUrl ?? null)
  const home = weekly ? "#/" : query("#/", { season })
  function search(q: string) {
    const params = new URLSearchParams(location.hash.split("?")[1])
    if (q) params.set("q", q)
    else params.delete("q")
    navigate("#/board" + (params.size ? "?" + params : ""), true)
  }
  const keyword = term.trim().toLowerCase()
  const entries = board.data?.rows ?? []
  const rows = keyword ? entries.filter(row =>
    [row.nameCn, "charRaw" in row ? row.charRaw + " " + row.animeRaw : row.titleRaw]
      .join(" ").toLowerCase().includes(keyword)) : entries
  return <section className="board-page">
    <header className="board-title">
      <a className="icon" href={home} onClick={e => {
        e.preventDefault()
        back(home, path => path === "#/" || /^#\/anime\/\d+$/.test(path))
      }} aria-label="返回"><ArrowLeft /></a>
      <SeasonMenu {...menu} align="left" />
      <h1>完整榜单</h1>
    </header>
    <Segmented value={kind} onChange={select} />
    <label className="searchbox"><Search size={18} />
      <input type="search" placeholder="在本榜中搜索" aria-label="榜内搜索"
        value={term} onChange={e => search(e.target.value)} />
    </label>
    {board.data ? <>
      <p className="source">共 {rows.length} {kind === "anime" ? "部番剧" : "位角色"}<time dateTime={board.data.indexedAt}>{board.data.indexedAt.slice(0, 10)} 更新</time></p>
      {rows.length ? <RankingList season={season} period={weekly ? "weekly" : "seasonal"} key={kind + season + weekly} rows={rows} /> :
        <p className="empty">{keyword ? "未找到匹配结果" : weekly ? "近 7 天暂无该榜单数据" : "本季暂无该榜单数据"}</p>}
    </> : board.error ? <LoadError error={board.error} retry={board.refetch} /> : <Skeleton />}
  </section>
}
