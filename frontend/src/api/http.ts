export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) {
    super(message)
    this.name = "ApiError"
  }

  get computing() { return this.status === 202 && this.code === "computing" }
}

export function query(path: string, params: Record<string, string | number | undefined>) {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") search.set(key, String(value))
  }
  return search.size ? path + "?" + search : path
}

type Options = { signal?: AbortSignal; token?: string; method?: "POST" | "DELETE"; body?: unknown }

export async function request<T>(path: string, options: Options = {}): Promise<T> {
  const { signal, token, method, body } = options
  const headers = new Headers()
  if (token) headers.set("Authorization", "Bearer " + token)
  if (body !== undefined) headers.set("Content-Type", "application/json")
  let response: Response
  let raw: string
  try {
    response = await fetch("/api" + path, {
      signal, method, headers, body: JSON.stringify(body), cache: "no-store"
    })
    raw = await response.text()
  } catch (error) {
    if (signal?.aborted) throw error
    throw new ApiError(0, "network_error", "无法连接服务器")
  }

  const { status } = response
  let data
  try { data = raw ? JSON.parse(raw) : null }
  catch { throw new ApiError(status, "invalid_json", "服务响应格式异常") }
  if (!response.ok) {
    const detail = data?.detail ?? data
    const message = typeof detail === "string" ? detail : detail?.message
    throw new ApiError(status, detail?.code ?? "http_error", message || "请求失败 · " + status)
  }
  // Admin 的 202 是任务回执，曲线的 202 需要稍后重试。
  if (status === 202 && (!method || data?.status === "computing")) {
    throw new ApiError(status, "computing", "曲线计算中")
  }
  if (!method && data == null) throw new ApiError(status, "empty_response", "服务未返回数据")
  return data as T
}
