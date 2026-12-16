import { useState } from "react"
import { ChevronDown, Crown, Heart, History, Trophy, X } from "lucide-react"
import { useHeatHall } from "../api/heat"
import { favorites, recent, type LibraryItem } from "../lib/history"
import { formatHeatScore, formatSeason, formatTitle } from "../lib/format"
import { animeLink } from "../lib/router"
import { Cover } from "../ui/Cover"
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
  const { data, error, refetch } = useHeatHall()
  const [allSeasons, setAllSeasons] = useState(false)
  const [allTitles, setAllTitles] = useState(false)
  if (!data) return <section className="archive">
    <h2><Crown size={18} />历季霸权墙</h2>
    {error ? <button onClick={() => refetch()}>读取失败，点此重试</button> :
      <p role="status">正在读取历季热榜…</p>}
  </section>
  const { champions, hall } = data
  const peak = hall[0]?.score ?? 0
  return <>
    <section className="archive">
      <h2><Crown size={18} />历季霸权墙 <small>{champions.length} 季</small></h2>
      {!champions.length ? <p>暂无季度记录</p> :
        <div className="champion-wall">
          {champions.slice(0, allSeasons ? undefined : 12).map(item =>
            <a key={item.season} href={"#/?season=" + item.season}>
              <Cover url={item.coverUrl} />
              <small>{formatSeason(item.season)}</small>
              <strong>{formatTitle(item)}</strong>
            </a>)}
        </div>}
      {champions.length > 12 && <button className="archive-more" aria-expanded={allSeasons}
        onClick={() => setAllSeasons(!allSeasons)}>
        {allSeasons ? "收起" : `展开全部 ${champions.length} 季`} <ChevronDown size={15} />
      </button>}
    </section>
    <section className="archive">
      <h2><Trophy size={18} />历史热度殿堂 <small>TOP {hall.length || 50}</small></h2>
      {!hall.length && <p>暂无历史热度记录</p>}
      {hall.slice(0, allTitles ? undefined : 20).map((item, index) =>
        <a className="hall-row" key={item.animeId} href={item.bgmId ? animeLink(item.bgmId) : undefined}>
          <b>{String(index + 1).padStart(2, "0")}</b>
          <Cover url={item.coverUrl} />
          <div>
            <strong>{formatTitle(item)}</strong>
            <small>{formatSeason(item.season)} · 季榜 #{item.rank}</small>
            <span className="hall-track" aria-hidden>
              <i style={{ width: (peak > 0 ? Math.max(0, item.score / peak) * 100 : 0) + "%" }} />
            </span>
          </div>
          <span className="hall-score"><small>峰值热度</small>{formatHeatScore(item.score)}</span>
        </a>)}
      {hall.length > 20 && <button className="archive-more" aria-expanded={allTitles}
        onClick={() => setAllTitles(!allTitles)}>
        {allTitles ? "收起" : `展开前 ${hall.length} 名`} <ChevronDown size={15} />
      </button>}
    </section>
  </>
}

export default function DiscoverPage() {
  const saved = favorites.useItems()
  const history = recent.useItems()
  useAura(saved.find(item => item.coverUrl)?.coverUrl ?? history.find(item => item.coverUrl)?.coverUrl ?? null)
  return <div className="discover">
    <SearchBox />
    <Shelf saved items={saved} />
    <Shelf items={history} />
    <Archive />
  </div>
}
