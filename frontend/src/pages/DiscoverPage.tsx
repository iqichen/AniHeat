import { lazy, Suspense, useState, type ReactNode } from "react"
import { ChevronDown, Crown, Heart, History, Search, Trophy, X } from "lucide-react"
import { useHeatHall } from "../api/heat"
import { favorites, recent, type LibraryItem } from "../lib/history"
import { formatHeatScore, formatSeason, formatTitle } from "../lib/format"
import { animeLink, useEntryState, useShelfPosition } from "../lib/router"
import { MeterFill } from "../ui/MeterFill"
import { Cover } from "../ui/Cover"
import { useAura } from "../features/stage/AuraBackdrop"
import "../styles/discover.css"

const SearchModal = lazy(() => import("../components/SearchModal"))

function Shelf({ items, saved = false, action }: { items: LibraryItem[]; saved?: boolean; action?: ReactNode }) {
  const restoreLeft = useShelfPosition(saved ? "savedLeft" : "recentLeft")
  const store = saved ? favorites : recent
  const [undo, setUndo] = useState<{ removed: LibraryItem[]; index: number } | null>(null)
  const [error, setError] = useState(false)
  const label = saved ? "我的收藏" : "最近浏览"
  const Icon = saved ? Heart : History

  function change(ok: boolean, removed: LibraryItem[] = [], index = 0) {
    setError(!ok)
    if (ok) setUndo(removed.length ? { removed, index } : null)
  }

  return <section className="shelf">
    <div className="shelf-title">
      <h2><Icon size={18} />{label} <small>{items.length}</small></h2>
      {(!!items.length || action) && <div className="shelf-actions">
        {!!items.length && <button className="shelf-clear" aria-label={"清空" + label} onClick={() => change(store.clear(), items)}>清空</button>}
        {action}
      </div>}
    </div>
    {!!items.length && <div className="shelf-track" ref={restoreLeft}>
      {items.map((item, index) => <div className="shelf-item" key={item.bgmId}>
        <a href={animeLink(item.bgmId)}>
          <Cover url={item.coverUrl} />
          <strong>{item.title}</strong>
          {item.season && <small>{formatSeason(item.season)}</small>}
        </a>
        <button onClick={() => change(store.remove(item.bgmId), [item], index)}
          aria-label={"从" + label + "移除" + item.title}><X size={14} /></button>
      </div>)}
    </div>}
    {error ? <p role="alert">保存失败，请检查浏览器存储权限。</p> :
      undo ? <div className="shelf-undo" role="status">已移除 {undo.removed.length} 部作品
        <button onClick={() => change(store.restore(undo.removed, undo.index))}>撤销</button>
      </div> : !items.length && <p>{saved ? "在番剧详情页点亮爱心，即可收藏。" : "浏览过的番剧会出现在这里，最多保留 12 部。"}</p>}
  </section>
}

function Archive() {
  const { data, error, refetch } = useHeatHall()
  const [allSeasons, setAllSeasons] = useEntryState("allSeasons", false)
  const [allTitles, setAllTitles] = useEntryState("allTitles", false)
  if (!data) return <section className="archive">
    <h2><Crown size={18} />历季霸权墙</h2>
    {error ? <p role="alert">加载失败 <button className="link" onClick={() => refetch()}>重试</button></p> :
      <p role="status">正在加载…</p>}
  </section>
  const { champions, hall } = data
  const peak = hall[0]?.score ?? 0
  return <>
    <section className="archive">
      <h2><Crown size={18} />历季霸权墙 <small>{champions.length} 季</small></h2>
      {!champions.length ? <p>暂无季度记录</p> :
        <div className="champion-wall">
          {champions.slice(0, allSeasons ? undefined : 12).map(item => {
            const season = "#/?season=" + item.season
            const href = item.bgmId != null && Number.isSafeInteger(item.bgmId) && item.bgmId > 0 ? animeLink(item.bgmId, item.season) : season
            const title = formatTitle(item)
            return <div key={item.season}>
              <a href={href} aria-label={title}><Cover url={item.coverUrl} /></a>
              <a href={season}><small>{formatSeason(item.season)}</small></a>
              <a href={href}><strong>{title}</strong></a>
            </div>
          })}
        </div>}
      {champions.length > 12 && <button className="archive-more" aria-expanded={allSeasons}
        onClick={() => setAllSeasons(!allSeasons)}>
        {allSeasons ? "收起" : `展开全部 ${champions.length} 季`} <ChevronDown size={15} />
      </button>}
    </section>
    <section className="archive">
      <h2><Trophy size={18} />历史热度殿堂 {!!hall.length && <small>TOP {hall.length}</small>}</h2>
      {!hall.length && <p>暂无历史热度记录</p>}
      {hall.slice(0, allTitles ? undefined : 20).map((item, index) =>
        <a className="hall-row" key={item.animeId} href={item.bgmId ? animeLink(item.bgmId, item.season) : undefined}>
          <b>{String(index + 1).padStart(2, "0")}</b>
          <Cover url={item.coverUrl} />
          <div>
            <strong>{formatTitle(item)}</strong>
            <small>{formatSeason(item.season)} · 季榜 #{item.rank}</small>
            <span className="hall-track" aria-hidden>
              <MeterFill value={item.score} max={peak} />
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
  const [searchOpen, setSearchOpen] = useEntryState("searchOpen", false)
  const saved = favorites.useItems()
  const history = recent.useItems()
  useAura(saved.find(item => item.coverUrl)?.coverUrl ?? history.find(item => item.coverUrl)?.coverUrl ?? null)
  return <div className="discover">
    <Shelf saved items={saved} action={
      <button type="button" className="icon discover-search-btn" aria-label="全局搜索" onClick={() => setSearchOpen(true)}>
        <Search />
      </button>
    } />
    <Shelf items={history} />
    <Archive />
    {searchOpen && <Suspense fallback={<span className="audio-note" role="status">正在加载搜索…</span>}>
      <SearchModal close={() => setSearchOpen(false)} />
    </Suspense>}
  </div>
}
