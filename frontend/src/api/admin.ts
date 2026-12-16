import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { request } from "./http"
import type { Job, Jobs, RunBoard } from "./types"

// Session IDs are local to the mounted login. Never put bearer tokens in query keys.
export type AdminSession = { id: number; token: string }

function usePrivateQuery<T>({ id, token }: AdminSession, path: string, interval: number | false = false) {
  return useQuery({
    queryKey: ["admin", id, path],
    queryFn: ({ signal }) => request<T>("/admin/" + path, { signal, token }),
    staleTime: 0, gcTime: 0, retry: false, refetchInterval: interval
  })
}

export const useSession = (s: AdminSession) => usePrivateQuery<{ admin: boolean }>(s, "session")
export const useJobs = (s: AdminSession) => usePrivateQuery<Jobs>(s, "jobs", 4000)
export const useHealth = (s: AdminSession) => usePrivateQuery<Record<string, unknown>>(s, "health")

type Action = { type: "run"; body: RunBoard } | { type: "cancel"; jobId: string } | { type: "rebuild" }

export function useAdminAction({ id, token }: AdminSession) {
  const client = useQueryClient()
  return useMutation({
    gcTime: 0,
    mutationFn: async (action: Action) => {
      if (action.type === "run") {
        const job = await request<Job>("/admin/jobs", { token, method: "POST", body: action.body })
        return "任务 " + job.jobId + " · " + job.status
      }
      if (action.type === "cancel") {
        await request("/admin/jobs/" + encodeURIComponent(action.jobId), { token, method: "DELETE" })
        return "取消请求已受理"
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
