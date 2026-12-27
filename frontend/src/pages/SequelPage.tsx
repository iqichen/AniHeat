import { lazy, Suspense, useEffect, useRef, useState, type ReactNode } from "react"
import { Activity, ArrowLeft, ChevronDown, ChevronLeft, ChevronRight, Info, Search, X } from "lucide-react"
import { useCurveList, type CurveFilters } from "../api/curve"
import { useSeasons } from "../api/heat"
import type { CurveRow, Model, Predictions } from "../api/types"
import { formatPercent, formatSeason, formatTitle } from "../lib/format"
import { animeLink, back, navigate, useEntryState } from "../lib/router"
import BottomSheet from "../ui/BottomSheet"
import { MeterFill } from "../ui/MeterFill"
import { Cover } from "../ui/Cover"
import SeasonMenu from "../ui/SeasonMenu"
import { useAura } from "../features/stage/AuraBackdrop"
import { ProbabilityPill } from "../features/kizashi/ProbabilityPill"
import { isThreeYearModel, metrics, outcome, threeYearMetrics } from "../features/kizashi/forecast"
import "../features/kizashi/kizashi.css"
import "../styles/sequel.css"

const SearchModal = lazy(() => import("../components/SearchModal"))
const size = 20
const statuses = { pending: "待官宣", announced: "已官宣", completed: "已完结", all: "全部" }
type Status = keyof typeof statuses
type Sort = NonNullable<CurveFilters["sort"]>
const legacySorts = { ...metrics, announceDate: "官宣日期", startDate: "开播日期" }
const threeYearSorts = { ...legacySorts, ...threeYearMetrics }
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
const shortModel = (name: string) =>
  name === "HistGradientBoosting" ? "HGB" : name === "ExtraTrees" ? "ET" : name

function ModelInfo({ data, close }: { data?: Predictions; close: () => void }) {
  const model = data?.model
  const m = model?.metrics
  const threeYear = isThreeYearModel(model?.version)
  const auc = threeYear ? m?.auc ?? model?.auc : model?.auc
  const h = threeYear ? undefined : model?.highlights
  const s = threeYear ? undefined : model?.survival
  const title = `KIZASHI${model?.version ? ` ${model.version}` : ""} 模型说明`
  const metaParts = [
    model?.trainedAt ? `训练 ${model.trainedAt}` : data?.asOf ? `更新 ${data.asOf}` : null,
    m?.nTrain != null ? `${m.nTrain.toLocaleString("zh-CN")} 部历史样本` : null,
    model?.features != null ? `${model.features} 特征` : null,
  ].filter(Boolean)
  const lateYears = s?.lateMeanDays != null ? (s.lateMeanDays / 365).toFixed(1) : null
  const highPct = h?.highConfThreshold != null ? Math.round(h.highConfThreshold * 100) : 70
  const lowPct = h?.lowConfThreshold != null ? Math.round(h.lowConfThreshold * 100) : 10

  return <BottomSheet title={title} onClose={close} className="forecast-info">
    {metaParts.length > 0 && <p className="model-meta">{metaParts.join(" · ")}</p>}
    {h && h.top50Precision != null && h.highConfHitRate != null && h.lowConfRejectRate != null ? (
      <div className="model-tri" aria-label="历史预测表现">
        <div>
          <strong>{formatPct1(h.top50Precision)}</strong>
          <span>TOP 50 命中</span>
          <small>{h.top50Hits ?? "—"} / 50 部</small>
        </div>
        <div>
          <strong>{formatPct1(h.highConfHitRate)}</strong>
          <span>高概率命中</span>
          <small>≥{highPct}% · {h.highConfHits}/{h.highConfN}</small>
        </div>
        <div>
          <strong>{formatPct1(h.lowConfRejectRate)}</strong>
          <span>低概率排除</span>
          <small>&lt;{lowPct}% · {h.lowConfCorrect}/{h.lowConfN}</small>
        </div>
      </div>
    ) : (
      <dl>
        <div><dt>模型版本</dt><dd>{model?.version ?? "—"}</dd></div>
        <div><dt>更新日期</dt><dd>{data?.asOf ?? "—"}</dd></div>
        <div><dt>{threeYear ? "三年回测 AUC" : "AUC"}</dt><dd>{auc?.toFixed(3) ?? "—"}</dd></div>
        <div><dt>特征数</dt><dd>{model?.features ?? "—"}</dd></div>
      </dl>
    )}
    <div className="model-glossary">
      {threeYear ? <>
        <p><b>完结后三年</b>在完结日结束时，估计随后 1095 天内首次官宣续作的概率。季度榜按此排序。</p>
        <p><b>未来三年</b>截至预测日仍未官宣，从次日起再看 1095 天。等待期间的概率由模型滚动推算。</p>
        <p><b>未来 30 / 90 天</b>从预测日次日起，在对应期限内首次官宣的概率。推荐窗口取这 90 天内概率最高的一个 30 天区间。</p>
        {m?.top15Precision != null && <p><b>TOP15 命中率</b>每季首日按未来三年概率取前 15 名，统计随后三年内官宣的席位比例。同一作品可跨季重复上榜。</p>}
        <p><b>历史回算</b>新版模型从完结日起重算过去各时点，官宣当天停止。完结当日或更早已官宣的作品只展示结果。</p>
      </> : <>
        <p><b>剩余概率</b>至今未官宣的作品，今后获得续作的可能性。</p>
        <p><b>总概率</b>作品获得续作的整体可能性。季度榜按此排序。</p>
        <p><b>未来 30 / 90 天</b>从预测日算起，在对应时间内官宣续作的概率。</p>
      </>}
      {s?.lateShare != null && s.lateMeanDays != null && (
        <p><b>长尾分布</b>约 {formatPct1(s.lateShare)} 的续作属于晚官宣，平均等待 {Math.round(s.lateMeanDays)} 天（约 {lateYears} 年）。</p>
      )}
    </div>
    {(m || model?.auc != null || model?.ensemble?.length) && (
      <details className="model-tech">
        <summary>模型与验证指标</summary>
        <div className="model-tech-list">
          {(m?.auc ?? model?.auc) != null && (
            <div><span>{threeYear ? "完结日三年回测 AUC" : "折外整体 AUC (OOF)"}</span><b className="hi">{(m?.auc ?? model?.auc)!.toFixed(4)}</b></div>
          )}
          {threeYear && m?.top15Precision != null ? <>
            {m.brier != null && <div><span>完结日三年 Brier</span><b>{m.brier.toFixed(5)}</b></div>}
            {m.brier30 != null && <div><span>未来 30 天 Brier</span><b>{m.brier30.toFixed(6)}</b></div>}
            <div><span>TOP15 三年命中率</span><b>{(100 * m.top15Precision).toFixed(2)}%（{m.top15Hits}/{m.top15Slots} 席）</b></div>
          </> : threeYear ? <>
            {m?.pos != null && <div><span>三年内官宣</span><b>{m.pos} 部</b></div>}
            {m?.ece != null && <div><span>三年校准误差 ECE</span><b>{(m.ece * 100).toFixed(2)}%</b></div>}
            {m?.brier30 != null && m.brier90 != null && (
              <div><span>30 / 90 天 Brier</span><b>{m.brier30.toFixed(5)} / {m.brier90.toFixed(5)}</b></div>
            )}
            {m?.jointLogloss != null && <div><span>30 / 90 天联合对数损失</span><b>{m.jointLogloss.toFixed(5)}</b></div>}
          </> : <>
            {m?.time23Auc != null && <div><span>跨时间验证 Time-23 AUC</span><b>{m.time23Auc.toFixed(4)}</b></div>}
            {m?.recent25Auc != null && <div><span>近期验证 Recent-25 AUC</span><b>{m.recent25Auc.toFixed(4)}</b></div>}
            {m?.ece10 != null && <div><span>概率校准误差 ECE₁₀</span><b>{(m.ece10 * 100).toFixed(2)}%</b></div>}
          </>}
          {m?.brier != null && m?.logloss != null && (
            <div><span>{threeYear && "三年 "}Brier / LogLoss</span><b>{m.brier.toFixed(4)} / {m.logloss.toFixed(4)}</b></div>
          )}
          {m?.nTrain != null && m?.nOof != null && (
            <div><span>训练 / 折外样本</span><b>{m.nTrain.toLocaleString("zh-CN")} / {m.nOof.toLocaleString("zh-CN")}</b></div>
          )}
          {model?.ensemble?.length ? (
            <div><span>集成架构</span><b>{model.ensemble.map(shortModel).join(" + ")}</b></div>
          ) : null}
          {data?.asOf && <div><span>最新预测日</span><b>{data.asOf}</b></div>}
        </div>
      </details>
    )}
    <small className="model-disclaimer">{threeYear ? "历史回测使用了事后采集的部分市场数据，结果可能偏乐观。" : "历史验证基于折外回测统计，"}预测仅供参考，实际消息以官方发布为准。</small>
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
      <ProbabilityPill entry={row} /><small>{isThreeYearModel(row.modelVersion) ? threeYearMetrics.pTotal : metrics.pTotal} {formatPercent(row.pTotal)}</small>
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
      : <>{isThreeYearModel(row.modelVersion) ? threeYearMetrics.pTotal : metrics.pTotal} <b>{formatPercent(row.pTotal)}</b></>}</footer>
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

function Announcements({ model, onInfo }: { model?: Model; onInfo: () => void }) {
  const result = useCurveList({ status: "announced", sort: "announceDate", limit: 6 })
  const threeYear = isThreeYearModel(result.data?.model.version ?? model?.version)
  const s = threeYear ? undefined : model?.survival
  const latePct = s?.lateShare != null ? Math.round(s.lateShare * 100) : null
  const lateYears = s?.lateMeanDays != null ? (s.lateMeanDays / 365).toFixed(1) : null
  return <section>
    <div className="forecast-heading">
      <h2>{threeYear ? "近期官宣 · 完结日回算" : "近期官宣 · 预测回顾"}</h2>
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
          <b>{threeYear ? "三年回算" : "预测"} {formatPercent(row.pTotal)}</b>}
      </a>)}</Results>
    {latePct != null && lateYears != null && (
      <button type="button" className="forecast-tail" onClick={onInfo}>
        <Activity size={13} aria-hidden />
        <span>约 <b>{latePct}%</b> 的续作属于长尾晚官宣，平均等待约 <b>{lateYears} 年</b></span>
        <ChevronRight size={14} aria-hidden />
      </button>
    )}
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
  const sorts = isThreeYearModel(result.data?.model.version) ? threeYearSorts : legacySorts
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

export default function SequelPage({ params }: { params: URLSearchParams }) {
  const catalog = useSeasons()
  const seasons = catalog.data?.seasons.map(s => s.season) ?? []
  const explore = ["explore", "q", "year", "quarter", "status", "sort", "page"].some(key => params.has(key))
  return explore ? <Explorer params={params} seasons={seasons} /> : <Overview catalog={catalog} seasons={seasons} />
}

function Overview({ catalog, seasons }: { catalog: ReturnType<typeof useSeasons>; seasons: string[] }) {
  const [searchOpen, setSearchOpen] = useEntryState("searchOpen", false)
  const [info, setInfo] = useState(false)
  const [picked, setPicked] = useEntryState("picked", "")
  const selectedSeason = seasons.includes(picked) ? picked : seasons[0]
  const best = useCurveList({ status: "pending", sort: "pRemain", limit: 5 })
  const recent = useCurveList({ status: "pending", sort: "pNext30", limit: 10 })
  const topCover = best.data?.items.find(row => row.coverUrl)?.coverUrl ??
    recent.data?.items.find(row => row.coverUrl)?.coverUrl ?? null
  useAura(topCover)
  const meta = best.data ?? recent.data
  const model = meta?.model
  const threeYear = isThreeYearModel(model?.version)
  const auc = threeYear ? model?.metrics?.auc ?? model?.auc : model?.auc
  return <div className="observatory">
    <header className="forecast-top">
      <button type="button" className="kizashi-brand" aria-label="查看 KIZASHI 模型说明" onClick={() => setInfo(true)}>
        <Activity size={17} strokeWidth={2.4} />
        <strong>KIZASHI</strong>
        {model?.version && <span className="kizashi-ver">{model.version}</span>}
      </button>
      <button type="button" className="kizashi-auc" aria-label="查看预测说明" onClick={() => setInfo(true)}>
        {auc != null ? <><span>{threeYear ? "三年 AUC" : "AUC"}</span><b>{auc.toFixed(3)}</b></> : <span>模型说明</span>}
        <Info size={13} aria-hidden />
      </button>
      <button className="icon" aria-label="全局搜索" onClick={() => setSearchOpen(true)}><Search /></button>
    </header>
    {searchOpen && <Suspense fallback={<span className="audio-note" role="status">正在加载…</span>}>
      <SearchModal close={() => setSearchOpen(false)} />
    </Suspense>}
    <section>
      <div className="forecast-heading">
        <h2>{threeYear ? "未来三年最有望官宣" : "最有望推出续作"}</h2><small>待官宣</small>
        <button className="forecast-all" onClick={() => openExplorer()}>全部 <ChevronRight size={15} /></button>
      </div>
      <Results result={best}>{items => <>
        <Lead row={items[0]} />
        {items.length > 1 && <div className="forecast-ranks">
          {items.slice(1).map((row, i) => <Entry key={row.animeId} row={row} rank={i + 2} sort="pRemain" />)}
        </div>}
      </>}</Results>
      {!threeYear && model?.highlights?.top50Hits != null && (
        <button type="button" className="forecast-proof" onClick={() => setInfo(true)}>
          <span className="proof-tag">历史验证</span>
          <span>
            TOP 50 命中 <b>{model.highlights.top50Hits}/50</b>
            {model.highlights.highConfHitRate != null && <> · 高概率命中 <b>{formatPct1(model.highlights.highConfHitRate)}</b></>}
          </span>
          <ChevronRight size={14} aria-hidden />
        </button>
      )}
    </section>
    <section className="forecast-recent">
      <div className="forecast-heading"><h2>近期有望官宣</h2><small>未来 30 天</small></div>
      <Results result={recent}>{items =>
        <div className="forecast-rail">{items.map(row => <Ticket key={row.animeId} row={row} />)}</div>
      }</Results>
    </section>
    <section className="forecast-season">
      <div className="forecast-heading">
        <h2>{threeYear ? "季度榜 · 完结后三年" : "季度新番续作概率"}</h2>
        <SeasonMenu season={selectedSeason || ""} seasons={seasons} onSeason={setPicked} />
      </div>
      {selectedSeason ? <SeasonCards season={selectedSeason} /> :
        <p className="forecast-note" role={catalog.error ? "alert" : "status"}>{catalog.error ? <>加载失败 <button onClick={() => catalog.refetch()}>重试</button></>
          : catalog.isPending ? "正在加载…" : "暂无可选季度"}</p>}
    </section>
    <Announcements model={model} onInfo={() => setInfo(true)} />
    {info && <ModelInfo data={best.data ?? recent.data} close={() => setInfo(false)} />}
  </div>
}
