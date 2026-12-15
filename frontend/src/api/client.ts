import { useEffect, useState } from "react"

export type Kind = "anime" | "male" | "female"
type Num = number | null
type Named = { nameCn: string; nameJp: string }
type Cover = { coverUrl?: string | null }
type Subject = Named & Cover & { bgmId: number; season: string; bgmScore: Num }
type Forecast = {
  pTotal: Num; pRemain: Num; pNext30: Num; pNext90: Num
  announced: boolean; status: string
}
export type CurveRow = Named & Cover & Forecast & {
  bgmId: number; ipId: number; studio: string; startDate: string; endDate: string
  windowStart: string; windowEnd: string; windowProb: Num; announceDate: string
  season?: string; rank?: number; score?: number; seasonPct?: number
}
type Ranked = Cover & { rank: number; bgmId: number; ipId: number; score: number; seasonPct: Num; historyPct: Num }
export type BoardRow = Ranked & Forecast & { titleRaw: string; banLabel: string }
export type CharRow = Ranked & { charId: number; gender: string; charRaw: string; animeRaw: string }
type Season = { boardId: number; season: string; capturedAt: string; indexedAt: string; animeCount: number; maleCount: number; femaleCount: number }
export type Seasons = { seasons: Season[]; currentSeason: string; openSeasons: string[] }
export type Board = Omit<Season,"indexedAt"> & { boardType: Kind; hasPoster: boolean; posterUrl: string; rows: (BoardRow | CharRow)[] }
export type Quote = { id: number; text: string; char: string; work: string; lines: string[] }
type Model = { name: string; version: string; features: number | string[]; auc: Num; auc2y: Num; dateErrDays: Num }
export type Predictions = { items: CurveRow[]; model: Model; asOf: string; total?: number }
export type RecordRow = Partial<CurveRow & Ranked> & {
  titleRaw?: string; title?: string; charRaw?: string; charId?: number; charName?: string; animeRaw?: string; name?: string
}
export type Overview = {
  currentSeason: string; season: string; asOf: string; modelVersion: string; model: Model
  stats: { animeCount: number; characterCount: number; seasonCount: number; modelCount: number }
  heatTop: { anime: BoardRow[]; male: CharRow[]; female: CharRow[] }
  sequelTop: CurveRow[]; goldenWindows: CurveRow[]; quote: Quote | null
  quadrants: Record<"highHigh"|"highLow"|"lowHigh"|"lowLow"|"unknown", RecordRow[]>
}
export type Series = { day: number[]; p: number[]; end_day?: number; announce_day?: number; announced?: boolean; start_date?: string }
export type Detail = {
  anime: Subject & {
    ipId: number; ipOrder: number; malId: number; nameEn: string; type: string
    startDate: string; endDate: string; studio: string; tags: string[]; episodes: Num
    bgmVotes: Num; malScore: Num; malMembers: Num; sourceType: string
    bgmWish?: Num; bgmDoing?: Num; bgmCollect?: Num; bgmOnHold?: Num; bgmDropped?: Num
    pixivIllusts?: Num; biliHeat?: Num
  }
  producers?: { name: string; role: string | null }[]
  sourceWork?: {
    title: string | null; sourceType: string | null; status: string | null
    volumes: Num; chapters: Num; adaptedVolume: number | string | null
  } | null
  ip: { ipId: number; nameCn: string; aliases: string[]; sourceType: string; pixivIllusts: Num; biliHeat: Num; heatUpdatedAt: string } | null
  characters: (Named & { charId: number; gender: string; role: string })[]
  heatHistory: RecordRow[]; ipHistory: RecordRow[]; characterRanks: RecordRow[]; peers: RecordRow[]
  curve: CurveRow | null; series: Series | null
}
export type Search = {
  anime: Subject[]; ips: (Named & { ipId: number })[]
  characters: (Named & { bgmCharId: number; ipId: number; gender: string })[]
}
export type Catalog = { season: string; rows: { id: number; bgmId: number; title: string; commonName: string; kind: string; ratingCount: number; compute: boolean; banLabel: string }[] }
export type Job = { jobId?: string; id?: string; season?: string; status?: string; progress?: number; message?: string }
export type Jobs = { running: boolean; current: Job | null; queue: Job[] }

export function query(path: string, params: Record<string,string|number>) {
  const q = new URLSearchParams()
  for (const [key,value] of Object.entries(params)) if (value !== "") q.set(key,String(value))
  return path + (q.toString() ? "?" + q : "")
}
type Options = { signal?: AbortSignal; token?: string; method?: "POST"|"DELETE"; body?: unknown }
export async function request<T>(path: string, options: Options = {}): Promise<T> {
  const {signal, token, method, body} = options
  const headers = new Headers()
  if (token) headers.set("Authorization","Bearer " + token)
  if (body !== undefined) headers.set("Content-Type","application/json")
  const res = await fetch("/api" + path,{ signal, method, headers, body: JSON.stringify(body), cache:"no-store" })
  const raw = await res.text()
  let data
  try { data = raw ? JSON.parse(raw) : null }
  catch { throw new Error("服务响应异常 · " + res.status) }
  if (!res.ok) {
    const message = data?.detail ?? data?.message
    throw new Error([401,403].includes(res.status) ? "口令无效或已过期" :
      typeof message === "string" ? message : "请求失败 · " + res.status + (message ? " " + JSON.stringify(message) : ""))
  }
  if (!method && data == null) throw new Error("服务未返回数据")
  return data as T
}
export function event(type: "visit"|"save"|"curve_open"|"curve_export") {
  void request("/event",{ method:"POST",body:{type} }).catch(()=>{})
}
export function useData<T>(path: string, token?: string, poll = 0) {
  const [state,set] = useState<{path:string; data?:T; error?:string}>({path:""})
  const [rev,refresh] = useState(0)
  useEffect(()=>{
    if (!path) return
    const controller = new AbortController()
    const {signal} = controller
    let timer: number | undefined
    async function load() {
      try {
        const data = await request<T>(path,{signal,token})
        if (!signal.aborted) set({path,data})
      } catch (e) {
        if (!signal.aborted) set({path,error:e instanceof Error ? e.message : "连接失败"})
      } finally {
        if (poll && !signal.aborted) timer = window.setTimeout(load,poll)
      }
    }
    void load()
    return ()=>{ controller.abort(); clearTimeout(timer) }
  },[path,token,poll,rev])
  return {data: state.path === path ? state.data : undefined, error: state.path === path ? state.error : undefined,
    retry: ()=>{set({path}); refresh(v=>v+1)} }
}
export function useDebounce(value:string) {
  const [result,set] = useState("")
  useEffect(()=>{const id=setTimeout(()=>set(value.trim()),250); return ()=>clearTimeout(id)},[value])
  return result
}
