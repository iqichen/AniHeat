import { lazy, Suspense, useLayoutEffect, useRef } from "react"
import { useRoute } from "../lib/router"
import { query } from "../api/http"
import { useStage } from "../api/stage"
import type { Kind } from "../api/types"
import MobileShell from "./MobileShell"
import StagePage from "../pages/StagePage"
import { Skeleton, LoadError } from "../ui/Skeleton"

const BoardPage = lazy(() => import("../pages/BoardPage"))
const DiscoverPage = lazy(() => import("../pages/DiscoverPage"))
const Sequel = lazy(() => import("../pages/SequelPage"))
const Anime = lazy(() => import("../pages/AnimePage"))
const Admin = lazy(() => import("../pages/AdminPage"))

export default function Router() {
  const route = useRoute()
  const last = useRef<string | null>(null)
  const previous = useRef<string | null>(null)
  const sequelScroll = useRef(0)
  useLayoutEffect(() => {
    if (last.current !== location.hash) {
      previous.current = last.current
      last.current = location.hash
    }
  })
  function back() {
    if (previous.current != null) history.back()
    else location.hash = "#/"
  }
  const path = route.path === "/heat" ? "/board" : route.path
  const { params } = route
  const id = /^\/anime\/(\d+)$/.exec(path)?.[1]
  const requested = params.get("season") || ""
  const type = params.get("type")
  const kind: Kind = type === "male" || type === "female" ? type : "anime"
  const home = path === "/"
  const board = path === "/board"
  const period = params.get("period")
  const requestWeekly = home ? !requested && period !== "seasonal" : board && period === "weekly"
  const stage = useStage(requestWeekly ? "" : requested, home || board, requestWeekly ? "weekly" : "seasonal")
  const season = stage.data?.season || (requestWeekly ? "" : requested)
  const weekly = stage.data?.period === "weekly"
  const menu = {
    season, seasons: stage.data?.seasons ?? [], weekly, hasWeekly: stage.data?.hasWeekly,
    onWeekly: () => { location.hash = board ? query("#/board", { period: "weekly", type: kind }) : "#/" },
    onSeason: (s: string) => { location.hash = board ? query("#/board", { season: s, type: kind }) : query("#/", { season: s }) }
  }
  const select = (type: Kind) => {
    location.hash = query(board ? "#/board" : "#/", weekly ? { period: "weekly", type } : { season, type })
  }
  useLayoutEffect(() => {
    const returning = path === "/sequel" && previous.current?.startsWith("#/anime/")
    window.scrollTo(0, returning ? sequelScroll.current : 0)
    if (path !== "/sequel") return
    const remember = () => { sequelScroll.current = window.scrollY }
    window.addEventListener("scroll", remember, { passive: true })
    return () => window.removeEventListener("scroll", remember)
  }, [path, requested, period, kind])

  return <MobileShell path={path} menu={menu} kind={kind}>
    <Suspense fallback={<Skeleton />}>
      {home ? <StagePage stage={stage} kind={kind} select={select} /> :
        board ? season ? <BoardPage key={season + weekly + kind + params.get("q")} initialQuery={params.get("q") ?? ""}
          menu={menu} kind={kind} select={select} /> :
          stage.error ? <LoadError error={stage.error} retry={stage.refetch} /> : <Skeleton /> :
        path === "/discover" ? <DiscoverPage /> :
        path === "/sequel" ? <Sequel params={params} /> :
        id ? <Anime key={id} id={id} back={back} /> :
        path === "/admin" ? <Admin /> : <a className="empty" href="#/">返回热榜</a>}
    </Suspense>
  </MobileShell>
}
