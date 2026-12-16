import type { ForecastState, ForecastSummary, Series } from "../../api/types"
import { formatPercent } from "../../lib/format"

export const forecastLabels: Record<Exclude<ForecastState, "ready">, string> = {
  airing_no_end_date: "播出结束后预测", missing_metadata: "预测资料不足",
  prior_only: "暂无独立预测", computing: "正在计算续作概率", announced: "续作已官宣",
  completed: "系列已完结", unavailable: "预测暂不可用"
}

export type Metric = "pTotal" | "pRemain" | "pNext30" | "pNext90"
export const metrics: Record<Metric, string> = {
  pTotal: "总概率", pRemain: "剩余概率", pNext30: "未来 30 天", pNext90: "未来 90 天"
}

export function outcome(c?: ForecastSummary | null) {
  if (c?.status === "completed") return "已完结"
  if (c?.announced || c?.status === "announced") return "已官宣"
  return ""
}

export function prediction(c: ForecastSummary | null, key: Metric = "pRemain") {
  return outcome(c) || (c?.predictionSource === "prior_only" ? "暂无独立预测" : "") || (c?.[key] == null ? "暂无预测" : formatPercent(c[key]))
}

export function dateAt(start: string | null, day: number) {
  if (typeof start !== "string" || !Number.isSafeInteger(day)) return ""
  const iso = start.slice(0, 10)
  if (!/^\d{4}-\d{2}-\d{2}$/.test(iso)) return ""
  const base = new Date(iso)
  if (!Number.isFinite(base.getTime()) || base.toISOString().slice(0, 10) !== iso) return ""
  const target = new Date(base.getTime() + day * 86400000)
  return target.getUTCFullYear() >= 1 && target.getUTCFullYear() <= 9999
    ? target.toISOString().slice(0, 10) : ""
}

export function samples(s?: Series | null) {
  if (!Array.isArray(s?.day) || !Array.isArray(s?.p)) return []
  const limit = (n: number | null) => n != null && Number.isSafeInteger(n) ? n : Infinity
  const last = Math.min(limit(s.todayDay), limit(s.announceDay))
  const points = new Map<number, number>()
  for (let i = 0; i < Math.min(s.day.length, s.p.length); i++) {
    const d = s.day[i], p = s.p[i]
    if (Number.isSafeInteger(d) && d >= 0 && d <= last && Number.isFinite(p) && p >= 0 && p <= 1) {
      points.set(d, p)
    }
  }
  return Array.from(points, ([d, p]) => ({ d, p })).sort((a, b) => a.d - b.d)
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
