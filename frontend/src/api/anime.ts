import { useQuery } from "@tanstack/react-query"
import { query, request } from "./http"
import type { Detail, Period, Search } from "./types"

export function useAnimeDetail(bgmId: number | null, series = true, season = "", period: Period = "seasonal") {
  return useQuery({
    queryKey: ["anime", "profile", bgmId, series, season, period],
    enabled: bgmId != null && Number.isSafeInteger(bgmId) && bgmId > 0,
    queryFn: ({ signal }) => request<Detail>(
      query("/anime/" + bgmId, {
        include: series ? "series" : undefined, season, period: period === "weekly" ? period : undefined
      }), { signal }),
    refetchInterval: q => q.state.data?.forecastState === "computing" ? 10_000 : false,
    staleTime: q => q.state.data?.forecastState === "computing" ? 10_000 : 300_000
  })
}

export const searchLimit = 12
export const maxSearchLimit = 100

export function useSearch(term: string, limit = searchLimit) {
  const q = term.trim()
  return useQuery<Search>({
    queryKey: ["anime", "search", q, limit],
    enabled: !!q,
    // Expanding a search should keep existing rows mounted, never a different term's rows.
    placeholderData: (previous, query) => query?.queryKey[2] === q ? previous : undefined,
    queryFn: ({ signal }) => request<Search>(query("/search", { q, limit }), { signal }),
    staleTime: 120_000
  })
}
