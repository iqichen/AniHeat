import { useQuery } from "@tanstack/react-query"
import { query, request } from "./http"
import type { Board, Kind, Period, RecordRow, Seasons } from "./types"

type HallEntry = {
  season: string; animeId: number; bgmId: number | null; nameCn: string | null
  titleRaw: string; score: number; coverUrl: string | null
}
type HeatHall = {
  champions: (Omit<HallEntry, "animeId"> & { animeId: number | null; animeCount: number })[]
  hall: (HallEntry & { rank: number })[]
}

export function useHeatHall() {
  return useQuery({
    queryKey: ["heat", "hall"],
    queryFn: ({ signal }) => request<HeatHall>("/heat/hall", { signal }),
    staleTime: 300_000
  })
}

export function useSeasons(enabled = true) {
  return useQuery({
    enabled,
    queryKey: ["heat", "seasons"],
    queryFn: ({ signal }) => request<Seasons>("/heat/seasons", { signal }),
    staleTime: 300_000
  })
}

export function useBoard(season: string, type: Kind, period: Period = "seasonal") {
  return useQuery({
    queryKey: ["heat", "board", season, type, period],
    queryFn: async ({ signal }) => {
      const board = await request<Board>(query("/heat/board", { season, type, period }), { signal })
      if (!Array.isArray(board.rows) || typeof board.capturedAt !== "string") throw new Error("榜单数据格式异常")
      return board
    },
    enabled: !!season
  })
}

export type TrendTarget = { charId: number; period?: Period } | { ipId: string }

export function useTrend(target: TrendTarget) {
  return useQuery({
    queryKey: ["heat", "trend", target],
    queryFn: ({ signal }) => request<{ rows: RecordRow[]; work?: RecordRow | null }>(query("/heat/trend", target), { signal }),
    staleTime: 300_000
  })
}
