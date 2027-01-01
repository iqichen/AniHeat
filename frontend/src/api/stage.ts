import { useQuery } from "@tanstack/react-query"
import { query, request } from "./http"
import type { Period, Stage } from "./types"

function useStageQuery(season: string, enabled: boolean, period: Period) {
  return useQuery({
    enabled,
    queryKey: ["stage", season, period],
    queryFn: ({ signal }) => request<Stage>(query("/aura/stage", { season, period }), { signal }),
    staleTime: 60_000
  })
}

export function useStage(season: string, enabled: boolean, period: Period) {
  const primary = useStageQuery(season, enabled, period)
  const data = primary.data
  // hasWeekly covers all seasons. A new quarter can precede its first weekly board.
  const latest = data?.seasons[0]
  const fallback = data?.period === "weekly" && data.season !== latest
  const verify = period === "seasonal" && data?.hasWeekly && data.season === latest
  const other = useStageQuery(fallback ? latest ?? "" : "", enabled && !!(fallback || verify),
    fallback ? "seasonal" : "weekly")
  const stage = fallback ? other : primary
  const weekly = period === "weekly" ? data : other.data
  const hasWeekly = !!stage.data?.hasWeekly && weekly?.period === "weekly" && weekly.season === stage.data.season
  return { data: stage.data, error: stage.error, refetch: stage.refetch, hasWeekly }
}
