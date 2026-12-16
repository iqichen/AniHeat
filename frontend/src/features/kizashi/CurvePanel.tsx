import type { ReactNode } from "react"
import { LoaderCircle } from "lucide-react"
import { useCurveDetail } from "../../api/curve"
import { ApiError } from "../../api/http"
import type { ForecastSummary, Series } from "../../api/types"
import { formatPercent } from "../../lib/format"
import { CurveChart, WindowBand } from "./CurveChart"
import { metrics, outcome, type Metric } from "./forecast"
import "./kizashi.css"

export function ForecastMetrics({ curve }: { curve: ForecastSummary | null }) {
  return <dl className="forecast-metrics">
    {(Object.keys(metrics) as Metric[]).map(k => <div key={k}>
      <dt>{metrics[k]}</dt><dd>{formatPercent(curve?.[k])}</dd>
    </div>)}
  </dl>
}

export function CurvePanel({ bgmId, curve, series, footer }: {
  bgmId: number | null; curve: ForecastSummary | null; series?: Series | null; footer?: (s: Series | null) => ReactNode
}) {
  const finished = curve?.status === "completed"
  const priorOnly = curve?.predictionSource === "prior_only" && !outcome(curve)
  const detail = useCurveDetail(series?.day.length || finished || priorOnly ? null : bgmId, curve?.generationId)
  const data = detail.data
  if (data && curve?.generationId && data.generationId !== curve.generationId)
    return <p className="curve-message">预测已更新，请刷新后查看最新曲线</p>
  if (priorOnly)
    return <p className="curve-message">仅有公共先验，暂无个体预测</p>
  const history = series?.day.length ? series : data ? {
    ...data.series, todayDay: data.todayDay, endDay: data.endDay,
    announceDay: data.announceDay, startDate: data.startDate
  } : null
  const error = detail.error ?? detail.failureReason
  const status = error instanceof ApiError ? error.status : null
  const state = outcome(curve) || (data?.completed ? "已完结" : data?.announced ? "已官宣" : "")
  const summary = curve ?? (data ? {
    status: null, announced: data.announced, pRemain: data.pRemain, pTotal: data.pTotal,
    pNext30: null, pNext90: null, windowProb: null, windowStart: null, windowEnd: null, announceDate: null
  } : null)
  return <div className="curve-panel">
    {state && <p className="outcome">{state}{curve?.announceDate && " · " + curve.announceDate}
      {state === "已完结" ? "，已停止续作预测" : "，仅展示官宣前的历史预测"}</p>}
    {!state && summary && <ForecastMetrics curve={summary} />}
    {state !== "已完结" && (history ? <CurveChart series={history} /> :
      !bgmId || status === 404 ? <p className="curve-message">暂无历史曲线</p> :
      detail.isPending ? <p className="curve-message" role="status"><LoaderCircle className="animate-spin" size={18} />
        {status === 202 ? "正在计算曲线，稍后自动更新" : "正在加载曲线"}</p> :
      <div className="curve-message" role="alert">
        {status === 503 ? "预测服务暂不可用" : status === 202 ? "曲线仍在计算中" : "曲线加载失败"}
        <button className="action-quiet" onClick={() => detail.refetch()}>重试</button>
      </div>)}
    {!state && <WindowBand curve={curve} />}
    {footer?.(history)}
  </div>
}
