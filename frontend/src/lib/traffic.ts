import { useEffect } from "react"

let visitor = ""
let entry = true

function identify() {
  if (visitor) return visitor
  const key = "aniheat.visitor"
  const fresh = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, "0")).join("")
  try {
    const saved = localStorage.getItem(key)
    visitor = saved && /^[a-f0-9]{32}$/.test(saved) ? saved : fresh
    if (visitor !== saved) localStorage.setItem(key, visitor)
  } catch { return fresh }
  return visitor
}

function referrer() {
  if (entry && document.referrer) {
    const host = new URL(document.referrer).hostname
    if (host && host !== location.hostname && /^[a-z0-9.-]{1,120}$/.test(host)) return host
  }
  return "direct"
}

export function usePageView(page: string, season?: string, id?: string, weekly?: boolean) {
  useEffect(() => {
    if (!page || (!season && ["home", "anime", "male", "female"].includes(page))) return
    // Defer until the navigation commits, including React StrictMode remounts.
    const timer = setTimeout(() => {
      const ua = navigator.userAgent
      const device = /iPad|Tablet|Android(?!.*Mobile)/i.test(ua) ? "tablet" :
        /Mobile|iPhone|Android/i.test(ua) ? "mobile" : "desktop"
      const body = { visitor: identify(), page, season, bgmId: id ? Number(id) : undefined, source: referrer(), device }
      entry = false
      void fetch("/api/views", { method: "POST", keepalive: true, referrerPolicy: "no-referrer",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).catch(() => {})
    }, 0)
    return () => clearTimeout(timer)
  }, [page, season, id, weekly])
}
