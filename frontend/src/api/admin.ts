import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect, useRef } from "react"
import { ApiError, request } from "./http"
import type { Job, Jobs, RunBoard } from "./types"

// Session IDs are local to the mounted login. Never put bearer tokens in query keys.
export type AdminSession = { id: number; token: string }

export const unauthorized = (error: unknown) => error instanceof ApiError && error.status === 401

function usePrivateQuery<T>({ id, token }: AdminSession, path: string, interval?: (data?: T) => number) {
  return useQuery({
    queryKey: ["admin", id, path],
    queryFn: ({ signal }) => request<T>("/admin/" + path, { signal, token }),
    staleTime: 0, gcTime: 0, retry: false, refetchInterval: q => unauthorized(q.state.error) ? false : interval?.(q.state.data) ?? false
  })
}

export const useSession = (s: AdminSession) => usePrivateQuery<{ admin: boolean }>(s, "session")
export function useJobs(s: AdminSession) {
  const client = useQueryClient()
  const seen = useRef(new Set<string>())
  const jobs = usePrivateQuery<Jobs>(s, "jobs", data =>
    data?.running || data?.queue.length ? 4000 : 30_000)
  useEffect(() => {
    if (!jobs.data) return
    const done = jobs.data.items.filter(job => job.status === "done" && job.kind === "board")
    if (done.some(job => seen.current.has(job.jobId))) {
      void client.invalidateQueries({ predicate: ({ queryKey: [area] }) =>
        area === "heat" || area === "stage" || area === "anime" })
    }
    seen.current = new Set([jobs.data.current, ...jobs.data.queue].flatMap(job => job ? [job.jobId] : []))
  }, [client, jobs.data])
  return jobs
}
export const useHealth = (s: AdminSession) => usePrivateQuery<Record<string, unknown>>(s, "health")

type Action = { type: "run"; body: RunBoard } | { type: "cancel"; jobId: string } | { type: "rebuild" }

export function useAdminAction({ id, token }: AdminSession) {
  const client = useQueryClient()
  return useMutation({
    gcTime: 0,
    mutationFn: async (action: Action) => {
      if (action.type === "run") {
        const job = await request<Job>("/admin/jobs", { token, method: "POST", body: action.body })
        return job.status === "queued" ? "任务已加入队列" : "任务已提交"
      }
      if (action.type === "cancel") {
        await request("/admin/jobs/" + encodeURIComponent(action.jobId), { token, method: "DELETE" })
        return "已提交取消请求"
      }
      await request("/admin/index/rebuild", { token, method: "POST" })
      return "索引与快照已重建"
    },
    onSuccess: (_, action) => client.invalidateQueries({
      predicate: ({ queryKey: [area, scope, path] }) => area === "admin"
        ? scope === id && path !== "session"
        : action.type === "rebuild"
    })
  })
}
