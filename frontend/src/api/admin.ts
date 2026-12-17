import { query, request } from "./http"

export type Counts = { views: number; visitors: number; sessions: number }
export type Row = Counts & { label: string; bgmId?: number }
export type Traffic = {
  sample?: boolean; start: string; end: string; first: string | null; active: number; total: Counts
  trend: Row[]; seasons: Row[]; anime: Row[]; sources: Row[]; devices: Row[]; pages: Row[]
  recent: { id: number; time: string; device: string; actions: number; views: number }[]
}

export type Visit = { id: number; time: string; page: string; title?: string; season?: string; counted: number }
export function activity(token:string, anchor:number, start:string, end:string, before?:number) {
  return request<{items: Visit[]; more:boolean}>(query("/admin/activity",{anchor,start,end,before}),{token})
}

export function traffic(token: string, period: string, start: string, end: string, signal: AbortSignal) {
  const dates = period === "custom" ? { start, end } : {}
  return request<Traffic>(query("/admin/traffic", { period, ...dates }), { token, signal })
}
