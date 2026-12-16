import { useState } from "react"
import { Heart, History, X } from "lucide-react"
import { useSeasons } from "../api/heat"
import { favorites, recent, type LibraryItem } from "../lib/history"
import { formatSeason } from "../lib/format"
import { animeLink } from "../lib/router"
import { Cover } from "../ui/Cover"
import SeasonPicker from "../ui/SeasonPicker"
import SearchBox from "../features/search/SearchBox"
import { useAura } from "../features/stage/AuraBackdrop"
import "../styles/discover.css"

function Shelf({ items, saved = false }: { items: LibraryItem[]; saved?: boolean }) {
  const store = saved ? favorites : recent
  const [undo, setUndo] = useState<LibraryItem[]>([])
  const [error, setError] = useState(false)
  const label = saved ? "我的收藏" : "最近浏览"
  const Icon = saved ? Heart : History

  function change(ok: boolean, removed: LibraryItem[] = []) {
    setError(!ok)
    if (ok) setUndo(removed)
  }

  return <section className="shelf">
    <div className="shelf-title">
      <h2><Icon size={18} />{label} <small>{items.length}</small></h2>
      {!!items.length && <button aria-label={"清空" + label} onClick={() => change(store.clear(), items)}>清空</button>}
    </div>
    {!!items.length && <div className="shelf-track">
      {items.map(item => <div className="shelf-item" key={item.bgmId}>
        <a href={animeLink(item.bgmId)}>
          <Cover url={item.coverUrl} />
          <strong>{item.title}</strong>
          {item.season && <small>{formatSeason(item.season)}</small>}
        </a>
        <button onClick={() => change(store.remove(item.bgmId), [item])}
          aria-label={"从" + label + "移除" + item.title}><X size={14} /></button>
      </div>)}
    </div>}
    {error ? <p role="alert">保存失败，请检查浏览器存储权限。</p> :
      undo.length ? <div className="shelf-undo" role="status">已移除 {undo.length} 部作品
        <button onClick={() => change(store.restore(undo))}>撤销</button>
      </div> : !items.length && <p>{saved ? "轻点档案页的爱心，收藏喜欢的作品。" : "浏览过的番剧会出现在这里，最多保留 12 部。"}</p>}
  </section>
}

function Archive() {
  const seasons = useSeasons()
  const keys = [...new Set(seasons.data?.seasons.map(s => s.season))].sort().reverse()
  return <section className="archive">
    <h2>历季热榜 <small>{keys.length ? keys.length + " 季" : ""}</small></h2>
    {seasons.isPending ? <p role="status">正在读取季度…</p> :
      seasons.error ? <button onClick={() => seasons.refetch()}>读取失败，点此重试</button> :
      !keys.length ? <p>暂无季度记录</p> :
      <SeasonPicker seasons={keys} onSelect={key => { location.hash = "#/?season=" + key }} />}
  </section>
}

export default function DiscoverPage() {
  const saved = favorites.useItems()
  const history = recent.useItems()
  useAura(saved.find(item => item.coverUrl)?.coverUrl ?? history.find(item => item.coverUrl)?.coverUrl ?? null)
  return <div className="discover">
    <h1>发现</h1>
    <SearchBox />
    <Shelf saved items={saved} />
    <Shelf items={history} />
    <Archive />
  </div>
}
