import { useCallback, useLayoutEffect, useState, useSyncExternalStore, type SetStateAction } from "react"
import { query } from "../api/http"
import type { Period } from "../api/types"

type Entry = { id: string; from?: string }
type View = { y: number; values: Map<string, unknown> }
const views = new Map<string, View>()
const newId = () => Math.random().toString(36).slice(2)
const hash = () => location.hash || "#/"

function readEntry(): Entry {
  const entry = history.state?.aniheat
  if (typeof entry?.id === "string") return entry
  // Direct links and unmanaged hash changes have no trusted predecessor.
  const fresh = { id: newId() }
  history.replaceState({ ...history.state, aniheat: fresh }, "")
  return fresh
}

function viewFor(id: string) {
  let view = views.get(id)
  if (!view) {
    view = { y: 0, values: new Map() }
    views.set(id, view)
    if (views.size > 100) views.delete(views.keys().next().value!)
  }
  return view
}

let snapshot = { entry: readEntry(), hash: hash(), restored: false }
let restoring = false
let goingBack = false
function remember() {
  if (!restoring) viewFor(snapshot.entry.id).y = window.scrollY
}

function sync() {
  const entry = readEntry()
  if (entry.id === snapshot.entry.id && hash() === snapshot.hash) return
  if (entry.id !== snapshot.entry.id) {
    goingBack = false
    remember()
  }
  const restored = entry.id === snapshot.entry.id ? snapshot.restored : views.has(entry.id)
  snapshot = { entry, hash: hash(), restored }
  window.dispatchEvent(new Event("aniheat:route"))
}

export function navigate(to: string, replace = false) {
  if (to === hash()) return
  if (replace) history.replaceState(history.state, "", to)
  else history.pushState({ aniheat: { id: newId(), from: hash() } }, "", to)
  sync()
  window.dispatchEvent(new Event("hashchange"))
}

export function back(fallback = "#/", source?: string | ((path: string) => boolean)) {
  if (goingBack) return
  const entry = history.state?.aniheat
  const from = entry?.id === snapshot.entry.id ? entry.from : undefined
  const path = typeof from === "string" ? from.split("?")[0] : ""
  if (path.startsWith("#/") && (typeof source === "function" ? source(path) : !source || path === source)) {
    goingBack = true
    history.back()
  } else {
    history.replaceState({ aniheat: { id: newId() } }, "", fallback)
    sync()
    window.dispatchEvent(new Event("hashchange"))
  }
}

function follow(e: MouseEvent) {
  if (e.defaultPrevented || e.button || e.metaKey || e.altKey || e.ctrlKey || e.shiftKey) return
  const link = e.composedPath().find((node): node is HTMLAnchorElement =>
    node instanceof HTMLAnchorElement && !!node.getAttribute("href")?.startsWith("#/"))
  if (!link || link.target || link.hasAttribute("download")) return
  e.preventDefault()
  navigate(link.hash)
}

function subscribe(fn: () => void) {
  const previous = history.scrollRestoration
  history.scrollRestoration = "manual"
  window.addEventListener("aniheat:route", fn)
  window.addEventListener("popstate", sync)
  window.addEventListener("hashchange", sync)
  document.addEventListener("click", follow)
  return () => {
    history.scrollRestoration = previous
    window.removeEventListener("aniheat:route", fn)
    window.removeEventListener("popstate", sync)
    window.removeEventListener("hashchange", sync)
    document.removeEventListener("click", follow)
  }
}

export function useShelfPosition(key: string) {
  const values = viewFor(snapshot.entry.id).values
  return useCallback((el: HTMLDivElement | null) => {
    if (!el) return
    el.scrollLeft = Number(values.get(key) ?? 0)
    return () => { values.set(key, el.scrollLeft) }
  }, [values, key])
}

// A modal can be hidden before React detaches its ref, so save while it is visible.
export function useListPosition(key: string, scope: string) {
  const values = viewFor(snapshot.entry.id).values
  return useCallback((el: HTMLDivElement | null) => {
    if (!el) return
    const saved = values.get(key) as { scope: string; y: number } | undefined
    // showModal() runs in a parent layout effect, after the list is attached.
    const frame = requestAnimationFrame(() => {
      el.scrollTop = saved?.scope === scope ? saved.y : 0
    })
    const remember = () => values.set(key, { scope, y: el.scrollTop })
    el.addEventListener("scroll", remember)
    return () => {
      cancelAnimationFrame(frame)
      el.removeEventListener("scroll", remember)
    }
  }, [values, key, scope])
}

// Keep UI state local to this history entry, including when a page is remounted.
export function useEntryState<T>(key: string, initial: T) {
  const values = viewFor(snapshot.entry.id).values
  const [, redraw] = useState(0)
  const read = () => values.has(key) ? values.get(key) as T : initial
  function set(value: SetStateAction<T>) {
    const next = typeof value === "function" ? (value as (prev: T) => T)(read()) : value
    if (Object.is(read(), next)) return
    values.set(key, next)
    redraw(n => n + 1)
  }
  return [read(), set] as const
}

export function useRoute() {
  const route = useSyncExternalStore(subscribe, () => snapshot)
  const [path, query] = route.hash.slice(1).split("?")
  useLayoutEffect(() => {
    const goal = viewFor(route.entry.id).y
    const root = document.getElementById("root")!
    restoring = true
    const stop = () => {
      restoring = false
      observer?.disconnect()
      clearTimeout(timer)
      window.removeEventListener("touchstart", stop)
      window.removeEventListener("wheel", stop)
      window.removeEventListener("keydown", stop)
    }
    const restore = () => {
      window.scrollTo(0, goal)
      if (!goal || (Math.abs(window.scrollY - goal) < 1 && !root.querySelector(".skeleton"))) stop()
    }
    // Lazy chunks, cached lists and asynchronous sections settle at different times.
    const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(restore) : null
    const timer = window.setTimeout(stop, 5000)
    observer?.observe(root)
    window.addEventListener("touchstart", stop, { passive: true })
    window.addEventListener("wheel", stop, { passive: true })
    window.addEventListener("keydown", stop)
    restore()
    return stop
  }, [route.entry.id])
  return { path: path || "/", params: new URLSearchParams(query), restored: route.restored }
}

export const animeLink = (id: number, season?: string | null, period: Period = "seasonal") =>
  query("#/anime/" + id, { season: season ?? undefined, period: period === "weekly" ? period : undefined })
