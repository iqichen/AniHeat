import { useMemo, type ReactNode } from "react"
import { LoaderCircle } from "lucide-react"
import { useCurveDetail } from "../../api/curve"
import { ApiError } from "../../api/http"
import type { ForecastSummary, Series, Snapshot } from "../../api/types"
import { formatPercent } from "../../lib/format"
import { CurveChart } from "./CurveChart"
import { isThreeYearModel, metrics, outcome, samples, threeYearMetrics, type Metric } from "./forecast"
import "./kizashi.css"

export function ForecastMetrics({ curve, threeYear }: { curve: ForecastSummary; threeYear: boolean }) {
  const labels = threeYear ? threeYearMetrics : metrics
  return <dl className="forecast-metrics">
    {(Object.keys(labels) as Metric[]).map(k => <div key={k}>
      <dt>{labels[k]}</dt><dd>{formatPercent(curve[k])}</dd>
    </div>)}
  </dl>
}

export function CurvePanel({ bgmId, curve, series, children }: {
  bgmId: number | null; curve: Snapshot | null; series?: Series | null
  children?: ReactNode
}) {
  const finished = curve?.status === "completed"
  const observed = curve?.predictionSource === "observed"
  const v3 = isThreeYearModel(curve?.modelVersion)
  const priorOnly = curve?.predictionSource === "prior_only" && !outcome(curve)
  const inline = useMemo(() => samples(series, v3).length > 0, [series, v3])
  const canFetch = bgmId != null && Number.isSafeInteger(bgmId) && bgmId > 0
  const detail = useCurveDetail(inline || finished || observed || priorOnly || !canFetch ? null : bgmId, curve?.generationId)
  const data = detail.data
  const threeYear = v3 || isThreeYearModel(data?.modelVersion)
  if (data && curve?.generationId && data.generationId !== curve.generationId)
    return <p className="curve-message">预测已更新，请刷新后查看最新曲线</p>
  if (priorOnly)
    return <p className="curve-message">暂无该作品的独立预测</p>
  if (observed || data?.predictionSource === "observed") {
    if (finished || data?.completed) return <p className="outcome">系列已完结，已停止续作预测。</p>
    const when = curve?.announceDate ?? data?.announceDate
    return <p className="outcome">续作已官宣{when && " · " + when}，无需预测。</p>
  }
  const history = inline ? series : data?.series ? {
    ...data.series, todayDay: data.todayDay, endDay: data.endDay,
    announceDay: data.announceDay, startDate: data.startDate
  } : null
  const error = detail.error ?? detail.failureReason
  const status = error instanceof ApiError ? error.status : null
  const state = finished || data?.completed ? "已完结" : outcome(curve) || (data?.announced ? "已官宣" : "")
  const summary = curve ?? (data ? {
    status: null, announced: data.announced, pRemain: data.pRemain, pTotal: data.pTotal,
    pNext30: null, pNext90: null, announceDate: null
  } : null)
  return <div className="curve-panel">
    {state && <p className="outcome">{state}{curve?.announceDate && " · " + curve.announceDate}
      {state === "已完结" ? "，已停止续作预测" : threeYear ? "，仅回算至官宣前一天" : "，仅展示官宣前的历史预测"}</p>}
    {!state && summary && <ForecastMetrics curve={summary} threeYear={threeYear} />}
    {threeYear && state !== "已完结" && <small>
      三年按 1095 天计算。仅完结日的三年官宣概率经过长期回测，后续按仍未官宣的条件滚动推算。历史曲线由新版模型回算。
    </small>}
    {state !== "已完结" && (history ? <CurveChart series={history} threeYear={threeYear}>{children}</CurveChart> :
      !canFetch || status === 404 || detail.isSuccess ? <p className="curve-message">暂无历史预测曲线</p> :
      detail.isPending ? <p className="curve-message" role="status"><LoaderCircle className="loading-icon" aria-hidden size={18} />
        {status === 202 ? "正在计算曲线，稍后自动更新" : "正在加载…"}</p> :
      <div className="curve-message" role="alert">
        {status === 503 ? "加载失败，预测服务暂不可用" : status === 202 ? "曲线仍在计算中" : "加载失败"}
        <button className="action-quiet" onClick={() => detail.refetch()}>重试</button>
      </div>)}
  </div>
}
