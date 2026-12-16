import { useState, type ReactNode } from "react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { ApiError } from "../api/http"

export function QueryProvider({ children }: { children: ReactNode }) {
  const [client] = useState(() => new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 60_000,
        refetchOnWindowFocus: false,
        retry: (count, error) => count < 1 && error instanceof ApiError &&
          (error.status === 0 || error.status >= 500)
      },
      mutations: { retry: false }
    }
  }))
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}
