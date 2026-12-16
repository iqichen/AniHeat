import { useEffect, useRef, useState, type ReactNode } from "react"
import { ChevronDown, ChevronLeft, ChevronRight, Search } from "lucide-react"
import { useCurveList, useCurveWindows, type CurveFilters } from "../api/curve"
import type { CurveRow, Predictions } from "../api/types"
import { formatTitle } from "../lib/format"
import { animeLink } from "../lib/router"
import { Cover } from "../ui/Cover"
import { useAura } from "../features/stage/AuraBackdrop"
import { ProbabilityPill } from "../features/kizashi/ProbabilityPill"
import { metrics, type Metric } from "../features/kizashi/forecast"
import "../features/kizashi/kizashi.css"
import "../styles/sequel.css"

const size = 20
const statuses = { pending: "待官宣", announced: "已官宣", completed: "已完结", all: "全部状态" }
const years = Array.from({ length: new Date().getFullYear() - 1958 }, (_, i) => String(new Date().getFullYear() + 1 - i))

function ModelHead({ data }: { data?: Predictions }) {
  const model = data?.model
  return <details className="model-head">
    <summary>
      <div className="model-label">KIZASHI {model?.version}
        {data?.asOf && <span>更新于 {data.asOf}</span>}
      </div>
      <h1>续作观测 <ChevronDown size={19} /></h1>
      <div className="model-facts">
        {model?.auc != null && <span>AUC {model.auc.toFixed(3)}</span>}
        {model?.features != null && <span>{model.features} 项特征</span>}
        <span>模型说明</span>
      </div>
    </summary>
    <p>总概率衡量作品获得续作的可能性。剩余概率以截至预测日仍未官宣为条件。
      黄金窗口是未来一年中官宣概率最高的连续 30 天，近期关注只看预测日之后的 30 天。模型估计仅供参考。</p>
  </details>
}

function Results({ result, children }: {
  result: ReturnType<typeof useCurveWindows>; children: ReactNode
}) {
  if (result.data?.items.length) return children
  if (result.error) return <div className="result-note">{result.error.message}
    <button className="action-quiet" onClick={() => result.refetch()}>重试</button></div>
  return <p className="result-note" role="status">{result.isPending ? "正在读取预测…" : "暂无匹配的预测"}</p>
}

function Entry({ row, metric, rank }: { row: CurveRow; metric: Metric | "windowProb"; rank?: number }) {
  const windowed = metric === "windowProb"
  const title = formatTitle(row)
  return <article className={windowed ? "window-card" : "prediction-row"}>
    <a href={row.bgmId ? animeLink(row.bgmId) : undefined}>
      {rank && <small>{String(rank).padStart(2, "0")}</small>}
      <Cover url={row.coverUrl} />
      <div><strong>{title}</strong>
        <small>{windowed ? row.windowStart + " → " + row.windowEnd :
          [row.startDate?.slice(0, 4), row.studio].filter(Boolean).join(" · ")}</small>
      </div>
    </a>
    <ProbabilityPill entry={row} metric={metric} />
  </article>
}

function firstCover(data?: Predictions) {
  return data?.items.find(row => row.coverUrl)?.coverUrl ?? null
}

function Explorer({ params, featured }: { params: URLSearchParams; featured: string | null }) {
  const term = params.get("q") ?? ""
  const [search, setSearch] = useState(term)
  const rawSort = params.get("sort") || ""
  const rawStatus = params.get("status") || ""
  const sort: Metric = Object.hasOwn(metrics, rawSort) ? rawSort as Metric : "pRemain"
  const status = Object.hasOwn(statuses, rawStatus) ? rawStatus as CurveFilters["status"] : "pending"
  const year = years.includes(params.get("year") || "") ? params.get("year")! : ""
  const requested = Number(params.get("page"))
  const page = Number.isSafeInteger(requested) && requested > 0 && requested < 100000000 ? requested : 1
  const heading = useRef<HTMLHeadingElement>(null)

  useEffect(() => {
    const timer = window.setTimeout(() => setSearch(term), 250)
    return () => clearTimeout(timer)
  }, [term])
  const result = useCurveList({ status, sort, year, q: search.trim(), limit: size, offset: (page - 1) * size })
  const filtered = search.trim() || year || rawSort || rawStatus || page > 1
  const topCover = filtered ? firstCover(result.data) : featured ?? firstCover(result.data)
  useAura(topCover)
  const total = result.data?.total
  const pages = Math.max(1, Math.ceil((total ?? 0) / size))
  function change(key: string, value: string) {
    const next = new URLSearchParams(location.hash.split("?")[1])
    if (value) next.set(key, value)
    else next.delete(key)
    if (key !== "page") next.delete("page")
    const hash = "#/sequel" + (next.size ? "?" + next : "")
    if (key === "q") {
      history.replaceState(history.state, "", hash)
      window.dispatchEvent(new Event("hashchange"))
    } else location.hash = hash
    if (key === "page") heading.current?.scrollIntoView({ block: "start" })
  }
  return <section className="explorer">
    <h2 ref={heading}>全量预测榜 <small>{total != null && "共 " + total + " 部"}</small></h2>
    <label className="searchbox"><Search size={17} />
      <input type="search" aria-label="搜索预测榜" placeholder="作品名或 Bangumi ID"
        value={term} onChange={e => change("q", e.target.value)} />
    </label>
    <div className="prediction-filters">
      <select aria-label="状态" value={status} onChange={e => change("status", e.target.value)}>
        {Object.entries(statuses).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
      </select>
      <select aria-label="年份" value={year} onChange={e => change("year", e.target.value)}>
        <option value="">全部年份</option>
        {years.map(y => <option key={y}>{y}</option>)}
      </select>
      <select aria-label="排序" value={sort} onChange={e => change("sort", e.target.value)}>
        {Object.entries(metrics).map(([k, v]) => <option key={k} value={k}>{v} ↓</option>)}
      </select>
    </div>
    {term !== search ? <p className="result-note">正在筛选…</p> :
      <Results result={result}>{result.data?.items.map(row =>
        <Entry key={row.animeId} row={row} metric={sort} />)}</Results>}
    {(pages > 1 || page > 1) && <div className="pager">
      <button className="action-quiet" disabled={page <= 1} onClick={() => change("page", String(Math.min(page - 1, pages)))}>
        <ChevronLeft size={15} />上一页</button>
      <small>{page} / {pages}</small>
      <button className="action-quiet" disabled={page >= pages} onClick={() => change("page", String(page + 1))}>
        下一页<ChevronRight size={15} /></button>
    </div>}
  </section>
}

export default function SequelPage({ params }: { params: URLSearchParams }) {
  const windows = useCurveWindows(12)
  const recent = useCurveList({ status: "pending", sort: "pNext30", limit: 5 })
  return <div className="observatory">
    <ModelHead data={windows.data ?? recent.data} />
    <section>
      <h2>黄金官宣窗口 <small>按窗口概率</small></h2>
      <Results result={windows}>
        <div className="window-rail">{windows.data?.items.map(row =>
          <Entry key={row.animeId} row={row} metric="windowProb" />)}</div>
      </Results>
    </section>
    <section>
      <h2>近期 30 天关注 <small>按未来 30 天概率</small></h2>
      <Results result={recent}>{recent.data?.items.map((row, i) =>
        <Entry key={row.animeId} rank={i + 1} row={row} metric="pNext30" />)}</Results>
    </section>
    <Explorer params={params} featured={firstCover(windows.data) ?? firstCover(recent.data)} />
  </div>
}
