import { useQuery } from "@tanstack/react-query"
import { query, request } from "./http"
import type { Period, Stage } from "./types"

export function useStage(season = "", enabled = true, period: Period = "seasonal") {
  return useQuery({
    enabled,
    queryKey: ["stage", season, period],
    queryFn: ({ signal }) => request<Stage>(query("/aura/stage", { season, period }), { signal }),
    refetchInterval: q => q.state.data?.top15.anime.some(r => r.forecastState === "computing") ? 10_000 : false,
    staleTime: 60_000
  })
}
