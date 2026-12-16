import { lazy, Suspense, useEffect, useRef, useState, type ReactNode } from "react"
import { Activity, ArrowLeft, ChevronDown, ChevronLeft, ChevronRight, Search, X } from "lucide-react"
import { useCurveList, type CurveFilters } from "../api/curve"
import { useSeasons } from "../api/heat"
import type { CurveRow, Predictions } from "../api/types"
import { formatPercent, formatSeason, formatTitle } from "../lib/format"
import { animeLink } from "../lib/router"
import BottomSheet from "../ui/BottomSheet"
import { Cover } from "../ui/Cover"
import SeasonMenu from "../ui/SeasonMenu"
import { useAura } from "../features/stage/AuraBackdrop"
import { ProbabilityPill } from "../features/kizashi/ProbabilityPill"
import { outcome } from "../features/kizashi/forecast"
import "../features/kizashi/kizashi.css"
import "../styles/sequel.css"

const SearchModal = lazy(() => import("../components/SearchModal"))
const size = 20
const statuses = { pending: "待官宣", announced: "已官宣", completed: "已完结", all: "全部" }
type Status = keyof typeof statuses
type Sort = NonNullable<CurveFilters["sort"]>
const sorts: Record<Sort, string> = {
  pRemain: "剩余概率", pTotal: "总概率", pNext30: "近30天", pNext90: "近90天",
  announceDate: "官宣日期", startDate: "开播日期"
}
// 每组首项为该状态的默认排序。
const sortsByStatus: Record<Status, [Sort, ...Sort[]]> = {
  pending: ["pRemain", "pTotal", "pNext30", "pNext90"],
  announced: ["announceDate", "pTotal", "startDate"],
  completed: ["startDate"],
  all: ["pTotal", "startDate"]
}
const href = (row: CurveRow) => row.bgmId ? animeLink(row.bgmId) : undefined
const monthDay = (date: string) => date.slice(5, 10).replace("-", "/")

function seasonLabel(row: CurveRow, fallback = "") {
  if (row.season) return formatSeason(row.season)
  if (row.startDate && /^\d{4}-\d{2}/.test(row.startDate)) {
    const year = row.startDate.slice(0, 4)
    const m = Number(row.startDate.slice(5, 7))
    const q = m <= 3 ? "01" : m <= 6 ? "04" : m <= 9 ? "07" : "10"
    return formatSeason(`${year}-${q}`)
  }
  return fallback ? formatSeason(fallback) : ""
}

function openExplorer(filters?: { quarter?: string; status: Status; sort: Sort }) {
  const params = new URLSearchParams({ explore: "1", ...filters })
  history.pushState({ sequelExplorer: true }, "", "#/sequel?" + params)
  window.dispatchEvent(new Event("hashchange"))
}

function closeExplorer() {
  if (history.state?.sequelExplorer) history.back()
  else location.replace("#/sequel")
}

function ModelInfo({ data, close }: { data?: Predictions; close: () => void }) {
  const model = data?.model
  return <BottomSheet title="KIZASHI 预测说明" onClose={close} className="forecast-info">
    <dl>
      <div><dt>模型版本</dt><dd>{model?.version ?? "—"}</dd></div>
      <div><dt>更新日期</dt><dd>{data?.asOf ?? "—"}</dd></div>
      <div><dt>AUC</dt><dd>{model?.auc?.toFixed(3) ?? "—"}</dd></div>
      <div><dt>特征数</dt><dd>{model?.features ?? "—"}</dd></div>
    </dl>
    <p><b>剩余概率</b> 截至预测日仍未官宣的作品，今后获得续作的可能性。</p>
    <p><b>总概率</b> 作品整体获得续作的可能性，本季榜按此排序。</p>
    <p><b>近30天 / 近90天</b> 从预测日算起，未来 30 天或 90 天内官宣的概率。</p>
    <small>预测仅供参考，实际消息以官方发布为准。</small>
  </BottomSheet>
}

type ListResult = ReturnType<typeof useCurveList>

function Results({ result, children }: { result: ListResult; children: (items: CurveRow[]) => ReactNode }) {
  if (result.data?.items.length) return children(result.data.items)
  return <p className="forecast-note" role="status">{result.error
    ? <>{result.error.message} <button onClick={() => result.refetch()}>重试</button></>
    : result.isPending ? "正在读取预测…" : "暂无匹配的预测"}</p>
}

function Progress({ value }: { value: number | null }) {
  return <span className="forecast-track" aria-hidden="true">
    <i style={{ width: formatPercent(value ?? 0) }} />
  </span>
}

function Lead({ row }: { row: CurveRow }) {
  const season = seasonLabel(row)
  return <article className="forecast-lead forecast-glass">
    <a href={href(row)}>
      <Cover url={row.coverUrl} priority />
      <div>
        <div className="lead-title-row"><b>NO.1</b><strong>{formatTitle(row)}</strong></div>
        {season && <small className="forecast-sub">{season}</small>}
      </div>
    </a>
    <div className="lead-values">
      <ProbabilityPill entry={row} /><small>总概率 {formatPercent(row.pTotal)}</small>
    </div>
    <Progress value={row.pRemain} />
  </article>
}

function Entry({ row, rank, sort }: { row: CurveRow; rank?: number; sort: Sort }) {
  const season = seasonLabel(row)
  const byDate = sort === "announceDate" || sort === "startDate"
  return <article className="forecast-row">
    <a href={href(row)}>
      {rank && <small>{String(rank).padStart(2, "0")}</small>}
      <Cover url={row.coverUrl} />
      <div>
        <strong>{formatTitle(row)}</strong>
        {season && <small className="forecast-sub">{season}</small>}
        {rank && <Progress value={row.pRemain} />}
      </div>
    </a>
    {byDate && (row.announced || row.status === "announced") && row.announceDate
      ? <time className="forecast-announcement" dateTime={row.announceDate}>{row.announceDate} 官宣</time>
      : <ProbabilityPill entry={row} metric={byDate ? "pTotal" : sort} />}
  </article>
}

function Ticket({ row }: { row: CurveRow }) {
  const season = seasonLabel(row)
  return <article className="forecast-ticket forecast-glass">
    <a href={href(row)}>
      <Cover url={row.coverUrl} />
      <strong>{formatTitle(row)}</strong>
      {season && <small className="forecast-sub">{season}</small>}
    </a>
    <div>近30天 <ProbabilityPill entry={row} metric="pNext30" /></div>
    <footer>{row.pNext90 != null
      ? <>未来 90 天 <b>{formatPercent(row.pNext90)}</b></>
      : <>总概率 <b>{formatPercent(row.pTotal)}</b></>}</footer>
  </article>
}

function SeasonCards({ season, onEmpty }: { season: string; onEmpty?: () => void }) {
  const result = useCurveList({ status: "all", season, sort: "pTotal", limit: 12 })
  const total = result.data?.total ?? 0
  useEffect(() => {
    if (onEmpty && result.data && result.data.total === 0) onEmpty()
  }, [onEmpty, result.data])
  if (result.data && !result.data.items.length) {
    return <p className="forecast-note">该季新番仍在播映或尚无续作预测快照</p>
  }
  return <Results result={result}>{items => <>
    <div className="forecast-grid">{items.map(row =>
      <article key={row.animeId} className="forecast-mini forecast-glass" data-outcome={outcome(row)}>
        <a href={href(row)}>
          <Cover url={row.coverUrl} />
          <strong>{formatTitle(row)}</strong>
          <small className="forecast-sub">{seasonLabel(row, season)}</small>
        </a>
        <ProbabilityPill entry={row} metric="pTotal" />
      </article>)}</div>
    {total > 12 && <button className="forecast-more"
      onClick={() => openExplorer({ quarter: season, status: "all", sort: "pTotal" })}>
      查看该季全部 {total} 部 <ChevronRight size={15} />
    </button>}
  </>}</Results>
}

function Announcements() {
  const result = useCurveList({ status: "announced", sort: "announceDate", limit: 6 })
  return <section>
    <div className="forecast-heading">
      <h2>近期官宣 · 命中回顾</h2>
      <button className="forecast-all" onClick={() => openExplorer({ status: "announced", sort: "announceDate" })}>
        全部已官宣 <ChevronRight size={15} />
      </button>
    </div>
    <Results result={result}>{items => items.map(row =>
      <a className="forecast-hit" key={row.animeId} href={href(row)}>
        <Cover url={row.coverUrl} />
        <div>
          <strong>{formatTitle(row)}</strong>
          <small className="forecast-sub">{seasonLabel(row)}
            {row.announceDate && <time dateTime={row.announceDate}>{monthDay(row.announceDate)} 官宣</time>}
          </small>
        </div>
        {row.pTotal != null && <b>预测 {formatPercent(row.pTotal)}</b>}
      </a>)}</Results>
  </section>
}

function Explorer({ params, seasons }: { params: URLSearchParams; seasons: string[] }) {
  const term = params.get("q") ?? ""
  const [search, setSearch] = useState(term)
  const [openFilter, setOpenFilter] = useState<"status" | "sort" | null>(null)
  const rawSort = params.get("sort") || ""
  const rawStatus = params.get("status") || ""
  const status = Object.hasOwn(statuses, rawStatus) ? rawStatus as Status : "pending"
  const options = sortsByStatus[status]
  const sort = options.find(key => key === rawSort) ?? options[0]
  const canSort = options.length > 1
  const season = params.get("quarter") || ""
  const year = params.get("year") || ""
  const page = Math.max(1, Math.min(100000000, Math.floor(Number(params.get("page"))) || 1))
  const listTop = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const timer = window.setTimeout(() => setSearch(term), 250)
    return () => window.clearTimeout(timer)
  }, [term])
  const result = useCurveList({ status, sort, season, year: /^\d{4}$/.test(year) ? year : "",
    q: search.trim(), limit: size, offset: (page - 1) * size })
  const total = result.data?.total
  const pages = Math.max(1, Math.ceil((total ?? 0) / size))

  function change(key: string, value: string) {
    const next = new URLSearchParams(params)
    next.set("explore", "1")
    if (value) next.set(key, value)
    else next.delete(key)
    if (key !== "page") next.delete("page")
    if (key === "status") next.set("sort", sortsByStatus[value as Status][0])
    if (key === "quarter") next.delete("year")
    if (key === "year") next.delete("quarter")
    history.replaceState(history.state, "", "#/sequel?" + next)
    window.dispatchEvent(new Event("hashchange"))
    if (key === "page") listTop.current?.scrollIntoView({ block: "start" })
  }

  return <div className="observatory explorer-page">
    <header className="explorer-top">
      <button type="button" className="icon" aria-label="返回续作预测" onClick={closeExplorer}><ArrowLeft /></button>
      <label className="searchbox explorer-search"><Search size={16} />
        <input type="search" aria-label="搜索预测" placeholder="搜索作品名或 Bangumi ID"
          value={term} onChange={e => change("q", e.target.value)} />
      </label>
    </header>
    <div className="explorer-bar" ref={listTop}>
      <button type="button" className="explorer-pill" aria-expanded={openFilter === "status"}
        onClick={() => setOpenFilter(v => v === "status" ? null : "status")}>
        {statuses[status]}<ChevronDown size={13} />
      </button>
      {canSort ? <button type="button" className="explorer-pill" aria-expanded={openFilter === "sort"}
        onClick={() => setOpenFilter(v => v === "sort" ? null : "sort")}>
        {sorts[sort]}<ChevronDown size={13} />
      </button> : <span className="explorer-pill">{sorts[sort]}</span>}
      <div className="explorer-season-wrap">
        <SeasonMenu season={season} seasons={seasons} onSeason={s => { setOpenFilter(null); change("quarter", s) }} align="left" />
        {(season || year) && <button type="button" className="explorer-clear" aria-label="清除时间筛选"
          onClick={() => change("quarter", "")}><X size={12} /></button>}
      </div>
      {total != null && term === search && <span className="explorer-count">{total} 部</span>}
    </div>
    {openFilter === "status" && <div className="forecast-chips" role="group" aria-label="状态">
      {Object.entries(statuses).map(([key, label]) =>
        <button key={key} aria-pressed={status === key} onClick={() => { change("status", key); setOpenFilter(null) }}>{label}</button>)}
    </div>}
    {canSort && openFilter === "sort" && <div className="forecast-chips forecast-chips-sort" role="group" aria-label="排序">
      {options.map(key =>
        <button key={key} aria-pressed={sort === key} onClick={() => { change("sort", key); setOpenFilter(null) }}>{sorts[key]}</button>)}
    </div>}
    {term !== search ? <p className="forecast-note">正在筛选…</p> :
      <Results result={result}>{items => items.map(row =>
        <Entry key={row.animeId} row={row} sort={sort} />)}</Results>}
    {(pages > 1 || page > 1) && <div className="forecast-pager">
      <button className="action-quiet" disabled={page <= 1} onClick={() => change("page", String(page - 1))}>
        <ChevronLeft size={15} />上一页</button>
      <small>{page} / {pages}</small>
      <button className="action-quiet" disabled={page >= pages} onClick={() => change("page", String(page + 1))}>
        下一页<ChevronRight size={15} /></button>
    </div>}
  </div>
}

export default function SequelPage({ params }: { params: URLSearchParams }) {
  const [searchOpen, setSearchOpen] = useState(false)
  useEffect(() => {
    const close = () => setSearchOpen(false)
    window.addEventListener("hashchange", close)
    return () => window.removeEventListener("hashchange", close)
  }, [])
  const [info, setInfo] = useState(false)
  const [picked, setPicked] = useState("")
  const catalog = useSeasons()
  const seasons = catalog.data?.seasons.map(s => s.season) ?? []
  const selectedSeason = picked || seasons[0]
  const best = useCurveList({ status: "pending", sort: "pRemain", limit: 5 })
  const recent = useCurveList({ status: "pending", sort: "pNext30", limit: 10 })
  const topCover = best.data?.items.find(row => row.coverUrl)?.coverUrl ??
    recent.data?.items.find(row => row.coverUrl)?.coverUrl ?? null
  useAura(topCover)
  const explore = ["explore", "q", "year", "quarter", "status", "sort", "page"].some(key => params.has(key))
  if (explore) return <Explorer params={params} seasons={seasons} />
  const meta = best.data ?? recent.data
  const model = meta?.model
  return <div className="observatory">
    <header className="forecast-top">
      <button type="button" className="kizashi-brand" aria-label="查看 KIZASHI 模型说明" onClick={() => setInfo(true)}>
        <span className="kizashi-title">
          <Activity size={17} strokeWidth={2.4} />
          <strong>KIZASHI</strong>
          {model?.version && <span className="kizashi-ver">{model.version}</span>}
        </span>
        <span className="kizashi-sub">
          <span>续作生存模型</span>
          {model?.auc != null && <><em>·</em><b>AUC {model.auc.toFixed(3)}</b></>}
          <em>·</em><span>预测说明</span>
          <ChevronRight size={12} />
        </span>
      </button>
      <button className="icon" aria-label="全局搜索" onClick={() => setSearchOpen(true)}><Search /></button>
    </header>
    {searchOpen && <Suspense fallback={<span className="audio-note" role="status">加载搜索…</span>}>
      <SearchModal close={() => setSearchOpen(false)} />
    </Suspense>}
    <section>
      <div className="forecast-heading">
        <h2>最可能出续作</h2><small>待官宣</small>
        <button className="forecast-all" onClick={() => openExplorer()}>全部 <ChevronRight size={15} /></button>
      </div>
      <Results result={best}>{items => <>
        <Lead row={items[0]} />
        {items.length > 1 && <div className="forecast-ranks forecast-glass">
          {items.slice(1).map((row, i) => <Entry key={row.animeId} row={row} rank={i + 2} sort="pRemain" />)}
        </div>}
      </>}</Results>
    </section>
    <section className="forecast-recent">
      <div className="forecast-heading"><h2>近期有望官宣</h2><small>未来 30 天</small></div>
      <Results result={recent}>{items =>
        <div className="forecast-rail">{items.map(row => <Ticket key={row.animeId} row={row} />)}</div>
      }</Results>
    </section>
    <section className="forecast-season">
      <div className="forecast-heading">
        <h2>本季新番续作概率</h2>
        <SeasonMenu season={selectedSeason || ""} seasons={seasons} onSeason={setPicked} />
      </div>
      {selectedSeason ? <SeasonCards season={selectedSeason}
        onEmpty={!picked && seasons.length > 1 ? () => setPicked(seasons[1]) : undefined} /> :
        <p className="forecast-note">{catalog.error ? <button onClick={() => catalog.refetch()}>季度加载失败，重试</button>
          : catalog.isPending ? "正在读取季度…" : "暂无季度"}</p>}
    </section>
    <Announcements />
    {info && <ModelInfo data={best.data ?? recent.data} close={() => setInfo(false)} />}
  </div>
}
