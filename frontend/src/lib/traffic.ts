import { useEffect } from "react"

const exclusion = "aniheat.exclude"
export function isExcluded() {
  try { return localStorage.getItem(exclusion) === "1" } catch { return false }
}

export function excludeBrowser(value: boolean) {
  if (value) localStorage.setItem(exclusion, "1")
  else localStorage.removeItem(exclusion)
}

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

export function usePageView(page: string, season?: string, id?: string, weekly?: boolean, charId?: number) {
  useEffect(() => {
    if (isExcluded()) return
    if (!page || (!season && ["home", "anime", "male", "female"].includes(page))) return
    function send() {
      if (document.hidden) return
      document.removeEventListener("visibilitychange", send)
      if (isExcluded()) return
      const ua = navigator.userAgent
      const device = /iPad|Tablet|Android(?!.*Mobile)/i.test(ua) ? "tablet" :
        /Mobile|iPhone|Android/i.test(ua) ? "mobile" : "desktop"
      const body = { visitor: identify(), page, season, charId, bgmId: id ? Number(id) : undefined, source: referrer(), device }
      entry = false
      void fetch("/api/views", { method: "POST", keepalive: true, referrerPolicy: "no-referrer",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).catch(() => {})
    }
    if (document.hidden) document.addEventListener("visibilitychange", send)
    else send()
    return () => document.removeEventListener("visibilitychange", send)
  }, [page, season, id, weekly, charId])
}
