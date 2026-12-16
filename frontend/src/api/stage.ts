import { useQuery } from "@tanstack/react-query"
import { query, request } from "./http"
import type { Period, Stage } from "./types"

export function useStage(season = "", enabled = true, period: Period = "seasonal") {
  return useQuery({
    enabled,
    queryKey: ["stage", season, period],
    queryFn: ({ signal }) => request<Stage>(query("/aura/stage", { season, period }), { signal }),
    staleTime: 60_000
  })
}
