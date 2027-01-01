import { useEffect, useRef, useState, type ReactNode } from "react"
import { ArrowLeft, ChevronDown, ChevronLeft, ChevronRight, CircleHelp, Search, X } from "lucide-react"
import { useCurveList, type CurveFilters } from "../api/curve"
import { useSeasons } from "../api/heat"
import type { CurveRow, Model } from "../api/types"
import { formatPercent, formatSeason, formatTitle } from "../lib/format"
import { animeLink, back, navigate, useEntryState } from "../lib/router"
import BottomSheet from "../ui/BottomSheet"
import { MeterFill } from "../ui/MeterFill"
import { Cover } from "../ui/Cover"
import SeasonMenu from "../ui/SeasonMenu"
import { useAura } from "../features/stage/AuraBackdrop"
import { ProbabilityPill } from "../features/kizashi/ProbabilityPill"
import { isThreeYearModel, metrics, outcome } from "../features/kizashi/forecast"
import "../features/kizashi/kizashi.css"
import "../styles/sequel.css"

const size = 20
const statuses = { pending: "待官宣", announced: "已官宣", completed: "已完结", all: "全部" }
type Status = keyof typeof statuses
type Sort = NonNullable<CurveFilters["sort"]>
const sorts = { ...metrics, announceDate: "官宣日期", startDate: "开播日期" }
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
  navigate("#/sequel?" + params)
}

function closeExplorer() {
  back("#/sequel", "#/sequel")
}

const formatPct1 = (v: number) => `${(v * 100).toFixed(1)}%`

function ModelInfo({ model, close }: { model?: Model; close: () => void }) {
  const m = model?.metrics
  const h = model?.highlights
  const samples = m?.nTrain?.toLocaleString("en-US")
  const top50 = h?.top50Precision ?? (h?.top50Hits != null ? h.top50Hits / 50 : null)
  const stats = top50 != null && h?.highConfHitRate != null && h.lowConfRejectRate != null ? [
    ["TOP 50 命中", formatPct1(top50)],
    ["高概率命中", formatPct1(h.highConfHitRate)],
    ["低概率排除", formatPct1(h.lowConfRejectRate)]
  ] : [
    ["预测精度 AUC", (m?.auc ?? model?.auc)?.toFixed(3)],
    ["历史时点验证", m?.nQueries?.toLocaleString("en-US")],
    ["历史番剧样本", samples && samples + " 部"]
  ]
  return <BottomSheet title={model?.version ? `KIZASHI ${model.version}` : "KIZASHI"} onClose={close} className="forecast-info">
    <p className="model-meta">AniHeat 自研续作预测模型，基于{samples && ` ${samples} 部`}历史番剧的热度、跨平台口碑与续作规律，持续追踪每部作品推出续作的可能性。</p>
    {stats.some(([, value]) => value) && <div className="model-tri" aria-label="历史预测表现">
      {stats.map(([label, value]) => value && <div key={label}><strong>{value}</strong><span>{label}</span></div>)}
    </div>}
    <div className="model-glossary">
      <p><b>续作概率</b>未官宣作品后续推出续作的可能性，随最新热度与时间动态更新。</p>
      <p><b>综合概率</b>作品完结时的整体续作潜力，便于同季横向对比。</p>
      <p><b>近期窗口</b>未来 30 / 90 天内官宣续作的可能性，用于捕捉临近官宣信号。</p>
    </div>
    <small className="model-disclaimer">预测仅供参考，具体消息以官方发布为准。</small>
  </BottomSheet>
}

type ListResult = ReturnType<typeof useCurveList>

function Results({ result, children }: { result: ListResult; children: (items: CurveRow[]) => ReactNode }) {
  if (result.data?.items.length) return children(result.data.items)
  return <p className="forecast-note" role={result.error ? "alert" : "status"}>{result.error
    ? <>加载失败 <button onClick={() => result.refetch()}>重试</button></>
    : result.isPending ? "正在加载…" : "暂无符合条件的预测"}</p>
}

function Progress({ value }: { value: number | null }) {
  return <span className="forecast-track" aria-hidden="true">
    <MeterFill value={value} />
  </span>
}

function Lead({ row }: { row: CurveRow }) {
  const season = seasonLabel(row)
  return <article className="forecast-lead">
    <a href={href(row)}>
      <Cover url={row.coverUrl} priority />
      <div>
        <div className="lead-title-row"><b>NO. 1</b><strong>{formatTitle(row)}</strong></div>
        {season && <small className="forecast-sub">{season}</small>}
      </div>
    </a>
    <div className="lead-values">
      <ProbabilityPill entry={row} /><small>{metrics.pTotal} {formatPercent(row.pTotal)}</small>
    </div>
    <Progress value={row.pRemain} />
  </article>
}

function Entry({ row, rank, sort }: { row: CurveRow; rank?: number; sort: Sort }) {
  const season = seasonLabel(row)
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
    {sort === "startDate" ? row.startDate
      ? <time className="forecast-announcement" dateTime={row.startDate}>{row.startDate} 开播</time>
      : <span className="forecast-announcement">开播日期未知</span>
      : sort === "announceDate" && (row.announced || row.status === "announced") && row.announceDate
      ? <time className="forecast-announcement" dateTime={row.announceDate}>{row.announceDate} 官宣</time>
      : <ProbabilityPill entry={row} metric={sort === "announceDate" ? "pTotal" : sort} />}
  </article>
}

function Ticket({ row }: { row: CurveRow }) {
  const season = seasonLabel(row)
  return <article className="forecast-ticket">
    <a href={href(row)}>
      <Cover url={row.coverUrl} />
      <strong>{formatTitle(row)}</strong>
      {season && <small className="forecast-sub">{season}</small>}
    </a>
    <div>未来 30 天 <ProbabilityPill entry={row} metric="pNext30" /></div>
    <footer>{row.pNext90 != null
      ? <>未来 90 天 <b>{formatPercent(row.pNext90)}</b></>
      : <>{metrics.pTotal} <b>{formatPercent(row.pTotal)}</b></>}</footer>
  </article>
}

function SeasonCards({ season }: { season: string }) {
  const result = useCurveList({ status: "all", season, sort: "pTotal", limit: 12 })
  const total = result.data?.total ?? 0
  if (result.data && !result.data.items.length) {
    return <p className="forecast-note">该季度暂无续作预测</p>
  }
  return <Results result={result}>{items => <>
    <div className="forecast-grid">{items.map(row =>
      <article key={row.animeId} className="forecast-mini" data-outcome={outcome(row)}>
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
  const threeYear = isThreeYearModel(result.data?.model.version)
  return <section>
    <div className="forecast-heading">
      <h2>近期已官宣</h2>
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
        {row.pTotal != null && row.predictionSource !== "observed" &&
          (!threeYear || (row.endDate && row.announceDate && row.announceDate > row.endDate)) &&
          <b>此前预测 {formatPercent(row.pTotal)}</b>}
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
  const rawQuarter = params.get("quarter") ?? ""
  const season = /^\d{4}-(01|04|07|10)$/.test(rawQuarter) ? rawQuarter : ""
  const year = !season && /^\d{4}$/.test(params.get("year") ?? "") ? params.get("year")! : ""
  const rawPage = params.get("page") ?? ""
  const page = /^\d+$/.test(rawPage) ? Math.max(1, Math.min(100000000, Number(rawPage))) : 1
  const listTop = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const timer = window.setTimeout(() => setSearch(term), 250)
    return () => window.clearTimeout(timer)
  }, [term])
  const result = useCurveList({ status, sort, season, year,
    q: search.trim(), limit: size, offset: (page - 1) * size })
  const total = result.data?.total
  const pages = total == null ? undefined : Math.max(1, Math.ceil(total / size))
  useAura(result.data?.items.find(row => row.coverUrl)?.coverUrl ?? null)
  useEffect(() => {
    const next = new URLSearchParams(params)
    if (!season) next.delete("quarter")
    if (!year) next.delete("year")
    const validPage = Math.min(page, pages ?? page)
    if (validPage === 1) next.delete("page")
    else next.set("page", String(validPage))
    if (next.toString() !== params.toString() && location.hash.startsWith("#/sequel?") &&
      new URLSearchParams(location.hash.split("?")[1]).toString() === params.toString()) {
      next.set("explore", "1")
      navigate("#/sequel?" + next, true)
    }
  }, [page, pages, params, season, year])

  function change(key: string, value: string) {
    const next = new URLSearchParams(params)
    next.set("explore", "1")
    if (value) next.set(key, value)
    else next.delete(key)
    if (key !== "page") next.delete("page")
    if (key === "status") next.set("sort", sortsByStatus[value as Status][0])
    if (key === "quarter") next.delete("year")
    if (key === "year") next.delete("quarter")
    navigate("#/sequel?" + next, true)
    if (key === "page") listTop.current?.scrollIntoView({ block: "start" })
  }

  return <div className="observatory explorer-page">
    <header className="explorer-top">
      <button type="button" className="icon" aria-label="返回续作预测" onClick={closeExplorer}><ArrowLeft /></button>
      <label className="searchbox explorer-search"><Search size={16} />
        <input type="search" aria-label="搜索预测" placeholder="搜索作品名"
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
    {term !== search ? <p className="forecast-note" role="status">正在搜索…</p> :
      <Results result={result}>{items => items.map(row =>
        <Entry key={row.animeId} row={row} sort={sort} />)}</Results>}
    {term === search && pages != null && page <= pages && pages > 1 && <div className="forecast-pager">
      <button className="action-quiet" disabled={page <= 1} onClick={() => change("page", String(page - 1))}>
        <ChevronLeft size={15} />上一页</button>
      <small>{page} / {pages}</small>
      <button className="action-quiet" disabled={page >= pages} onClick={() => change("page", String(page + 1))}>
        下一页<ChevronRight size={15} /></button>
    </div>}
  </div>
}

export default function SequelPage({ params, explore }: { explore: boolean; params: URLSearchParams }) {
  const catalog = useSeasons()
  const seasons = catalog.data?.seasons.map(s => s.season) ?? []
  return explore ? <Explorer params={params} seasons={seasons} /> : <Overview catalog={catalog} seasons={seasons} />
}

function Overview({ catalog, seasons }: { catalog: ReturnType<typeof useSeasons>; seasons: string[] }) {
  const [info, setInfo] = useState(false)
  const [picked, setPicked] = useEntryState("picked", "")
  const selectedSeason = seasons.includes(picked) ? picked : seasons[0]
  const best = useCurveList({ status: "pending", sort: "pRemain", limit: 5 })
  const recent = useCurveList({ status: "pending", sort: "pNext30", limit: 10 })
  const topCover = best.data?.items.find(row => row.coverUrl)?.coverUrl ??
    recent.data?.items.find(row => row.coverUrl)?.coverUrl ?? null
  useAura(topCover)
  const model = best.data?.model ?? recent.data?.model
  const m = model?.metrics
  const queries = m?.nQueries?.toLocaleString("en-US")
  const auc = m?.auc ?? model?.auc
  return <div className="observatory">
    <button type="button" className="kizashi-banner" aria-haspopup="dialog" onClick={() => setInfo(true)}>
      <span className="kizashi-brand"><strong>KIZASHI</strong>{model?.version}</span>
      <span className="kizashi-count">{queries ? <><b>{queries}</b>次验证</> : "续作预测模型"}</span>
      <span className="kizashi-auc">
        {auc != null ? <>AUC <b>{auc.toFixed(3)}</b></> : "模型说明"}
        <CircleHelp size={14} aria-label="查看模型说明" />
      </span>
      <span className="kizashi-track" aria-hidden>
        {auc != null && <span style={{ width: `${Math.max(0, Math.min(100, auc * 100)).toFixed(1)}%` }} />}
      </span>
    </button>
    <section>
      <div className="forecast-heading">
        <h2>最有望推出续作</h2><small>待官宣</small>
        <button className="forecast-all" onClick={() => openExplorer()}>全部 <ChevronRight size={15} /></button>
      </div>
      <Results result={best}>{items => <>
        <Lead row={items[0]} />
        {items.length > 1 && <div className="forecast-ranks">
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
        <h2>各季续作预测</h2>
        <SeasonMenu season={selectedSeason || ""} seasons={seasons} onSeason={setPicked} />
      </div>
      {selectedSeason ? <SeasonCards season={selectedSeason} /> :
        <p className="forecast-note" role={catalog.error ? "alert" : "status"}>{catalog.error ? <>加载失败 <button onClick={() => catalog.refetch()}>重试</button></>
          : catalog.isPending ? "正在加载…" : "暂无可选季度"}</p>}
    </section>
    <Announcements />
    {info && <ModelInfo model={model} close={() => setInfo(false)} />}
  </div>
}
