import { useQuery } from "@tanstack/react-query"
import { ApiError, query, request } from "./http"
import type { CurveStatus, CurveDetail, Predictions } from "./types"

export type CurveFilters = {
  status?: CurveStatus | "all"
  sort?: "pRemain" | "pTotal" | "pNext30" | "pNext90" | "announceDate" | "startDate"
  year?: string; season?: string; q?: string; limit?: number; offset?: number
}

export function useCurveList(filters: CurveFilters = {}) {
  return useQuery({
    queryKey: ["curve", "list", filters],
    queryFn: ({ signal }) => request<Predictions & { total: number }>(
      query("/curve/list", filters), { signal }),
    staleTime: 300_000
  })
}

export function useCurveWindows(limit = 30) {
  return useQuery({
    queryKey: ["curve", "windows", limit],
    queryFn: ({ signal }) => request<Predictions>(query("/curve/windows", { limit }), { signal }),
    staleTime: 300_000
  })
}

export function useCurveDetail(bgmId: number | null, generationId?: string | null) {
  return useQuery({
    queryKey: ["curve", "detail", bgmId, generationId],
    enabled: bgmId != null && bgmId > 0,
    queryFn: ({ signal }) => request<CurveDetail>(
      query("/curve/detail", { bgm_id: bgmId ?? undefined }), { signal }),
    retry: (count, error) => error instanceof ApiError && error.computing && count < 10,
    retryDelay: 3000,
    staleTime: 300_000
  })
}
