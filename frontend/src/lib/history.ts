import { useSyncExternalStore } from "react"
import type { Detail } from "../api/types"
import { formatTitle } from "./format"

export type LibraryItem = { bgmId: number; title: string; coverUrl: string | null; season: string | null }

function collection(key: string, limit?: number) {
  const listeners = new Set<() => void>()
  let cached = ""
  let items: LibraryItem[] = []

  function read() {
    const raw = localStorage.getItem(key) ?? "[]"
    if (raw === cached) return items
    const value: unknown = JSON.parse(raw)
    if (!Array.isArray(value)) throw new Error("本地记录格式错误")
    const ids = new Set<number>()
    const valid: LibraryItem[] = []
    for (const item of value) {
      if (!Number.isSafeInteger(item?.bgmId) || item.bgmId <= 0 || ids.has(item.bgmId) ||
          typeof item.title !== "string") continue
      ids.add(item.bgmId)
      valid.push({
        bgmId: item.bgmId, title: item.title,
        season: typeof item.season === "string" ? item.season : null,
        coverUrl: typeof item.coverUrl === "string"
          && item.coverUrl.startsWith("/api/cover/") && !item.coverUrl.startsWith("/api/cover/bgm/")
          ? item.coverUrl : null
      })
      if (valid.length === limit) break
    }
    cached = raw
    items = valid
    return items
  }

  function snapshot() {
    try { return read() } catch { return items }
  }

  function subscribe(listener: () => void) {
    const sync = (event: StorageEvent) => {
      if (event.key === key || event.key == null) listener()
    }
    listeners.add(listener)
    window.addEventListener("storage", sync)
    return () => {
      listeners.delete(listener)
      window.removeEventListener("storage", sync)
    }
  }

  function update(transform: (list: LibraryItem[]) => LibraryItem[]) {
    try {
      const next = transform(read()).slice(0, limit)
      localStorage.setItem(key, JSON.stringify(next))
    } catch { return false }
    listeners.forEach(notify => notify())
    return true
  }

  function add(anime: Detail["anime"]) {
    const bgmId = anime.bgmId
    if (!bgmId || bgmId < 0 || !Number.isSafeInteger(bgmId)) return false
    const item = { bgmId, title: formatTitle(anime), coverUrl: anime.coverUrl ?? null, season: anime.season }
    return update(list => [item, ...list.filter(a => a.bgmId !== bgmId)])
  }

  return {
    useItems: () => useSyncExternalStore(subscribe, snapshot, snapshot),
    add,
    remove: (id: number) => update(list => list.filter(a => a.bgmId !== id)),
    clear: () => update(() => []),
    restore: (removed: LibraryItem[], index: number) => update(list => {
      const missing = removed.filter(a => !list.some(b => b.bgmId === a.bgmId))
      return [...list.slice(0, index), ...missing, ...list.slice(index)]
    })
  }
}

export const favorites = collection("aniheat.favorites.v1")
export const recent = collection("aniheat.recent.v1", 12)
