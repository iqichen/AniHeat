import { useQuery } from "@tanstack/react-query"
import { query, request } from "./http"
import type { Board, Kind, RecordRow, Seasons } from "./types"

export function useSeasons(enabled = true) {
  return useQuery({
    enabled,
    queryKey: ["heat", "seasons"],
    queryFn: ({ signal }) => request<Seasons>("/heat/seasons", { signal }),
    staleTime: 300_000
  })
}

export function useBoard(season: string, type: Kind) {
  return useQuery({
    queryKey: ["heat", "board", season, type],
    queryFn: ({ signal }) => request<Board>(query("/heat/board", { season, type }), { signal }),
    enabled: !!season
  })
}

export type TrendTarget = { charId: number } | { ipId: string }

export function useTrend(target: TrendTarget) {
  return useQuery({
    queryKey: ["heat", "trend", target],
    queryFn: ({ signal }) => request<{ rows: RecordRow[]; work?: RecordRow | null }>(query("/heat/trend", target), { signal }),
    staleTime: 300_000
  })
}
