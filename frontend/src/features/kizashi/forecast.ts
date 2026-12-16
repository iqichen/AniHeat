import type { ForecastState, ForecastSummary, Series } from "../../api/types"
import { formatPercent } from "../../lib/format"

export const forecastLabels: Record<Exclude<ForecastState, "ready">, string> = {
  airing_no_end_date: "连载中 · 完结后预测", missing_metadata: "预测资料待补",
  prior_only: "仅有公共先验", computing: "预测计算中", announced: "续作已官宣",
  completed: "系列已完结", unavailable: "预测暂不可用"
}

export type Metric = "pTotal" | "pRemain" | "pNext30" | "pNext90"
export const metrics: Record<Metric, string> = {
  pTotal: "总概率", pRemain: "剩余概率", pNext30: "未来 30 天", pNext90: "未来 90 天"
}

export function outcome(c?: ForecastSummary | null) {
  if (c?.announced || c?.status === "announced") return "已官宣"
  if (c?.status === "completed") return "已完结"
  return ""
}

export function prediction(c: ForecastSummary | null, key: Metric | "windowProb" = "pRemain") {
  return outcome(c) || (c?.predictionSource === "prior_only" ? "公共先验" : "") || (c?.[key] == null ? "暂无预测" : formatPercent(c[key]))
}

export function hasWindow(c: ForecastSummary | null) {
  return !!(c && !outcome(c) && c.windowStart && c.windowEnd && c.windowProb != null)
}

export function dateAt(start: string | null, day: number) {
  if (!start) return ""
  const t = Date.parse(start.slice(0, 10)) + day * 86400000
  return Number.isFinite(t) ? new Date(t).toISOString().slice(0, 10) : ""
}

export function samples(s: Series) {
  const last = Math.min(s.todayDay ?? Infinity, s.announceDay ?? Infinity)
  return s.day.map((d, i) => ({ d, p: s.p[i] }))
    .filter(({ d, p }) => Number.isFinite(d) && d <= last && Number.isFinite(p) && p >= 0 && p <= 1)
}

export function nearest(points: ReturnType<typeof samples>, day: number) {
  let lo = 0, hi = points.length - 1
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (points[mid].d < day) lo = mid + 1
    else hi = mid
  }
  return lo && day - points[lo - 1].d <= points[lo].d - day ? lo - 1 : lo
}
