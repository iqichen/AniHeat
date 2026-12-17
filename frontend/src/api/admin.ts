import { query, request } from "./http"

export type Counts = { views: number; visitors: number; sessions: number }
export type Row = Counts & { label: string; bgmId?: number }
export type Traffic = {
  sample?: boolean; start: string; end: string; first: string | null; active: number; total: Counts
  trend: Row[]; seasons: Row[]; anime: Row[]; sources: Row[]; devices: Row[]; pages: Row[]
  recent: { time: string; page: string; device: string; title?: string; season?: string; bgmId?: number }[]
}

export function traffic(token: string, period: string, start: string, end: string, signal: AbortSignal) {
  const dates = period === "custom" ? { start, end } : {}
  return request<Traffic>(query("/admin/traffic", { period, ...dates }), { token, signal })
}
