import { lazy, Suspense, useLayoutEffect, useRef } from "react"
import { useRoute } from "../lib/router"
import { query } from "../api/http"
import { useStage } from "../api/stage"
import { useSeasons } from "../api/heat"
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
  const stage = useStage(requested, home)
  const catalog = useSeasons(!home)
  const seasons = (home && stage.data?.seasons) || catalog.data?.seasons.map(s => s.season) || []
  const season = (home && stage.data?.season) || requested || seasons[0] || ""
  const board = path === "/board"
  const navigate = (s: string, k: Kind) => {
    location.hash = query(board ? "#/board" : "#/", { season: s, type: k })
  }
  // Keep an implicit latest season implicit when changing tabs on the stage.
  const select = (k: Kind) => navigate(home ? requested : season, k)
  const onSeason = (s: string) => navigate(s, kind)
  useLayoutEffect(() => {
    const returning = path === "/sequel" && previous.current?.startsWith("#/anime/")
    window.scrollTo(0, returning ? sequelScroll.current : 0)
    if (path !== "/sequel") return
    const remember = () => { sequelScroll.current = window.scrollY }
    window.addEventListener("scroll", remember, { passive: true })
    return () => window.removeEventListener("scroll", remember)
  }, [path, requested, kind])

  return <MobileShell path={path} season={season} seasons={seasons} kind={kind}
    onSeason={onSeason}>
    <Suspense fallback={<Skeleton />}>
      {home ? <StagePage stage={stage} kind={kind} select={select} /> :
        board ? season ? <BoardPage key={season + kind + params.get("q")} initialQuery={params.get("q") ?? ""}
          season={season} seasons={seasons} onSeason={onSeason} kind={kind} select={select} /> :
          catalog.error ? <LoadError error={catalog.error} retry={catalog.refetch} /> :
          catalog.data ? <p className="empty">暂无季度榜单</p> : <Skeleton /> :
        path === "/discover" ? <DiscoverPage /> :
        path === "/sequel" ? <Sequel params={params} /> :
        id ? <Anime key={id} id={id} back={back} /> :
        path === "/admin" ? <Admin /> : <a className="empty" href="#/">返回热榜</a>}
    </Suspense>
  </MobileShell>
}
