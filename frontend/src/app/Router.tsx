import { lazy, Suspense, useLayoutEffect } from "react"
import { back, navigate, useRoute } from "../lib/router"
import { query } from "../api/http"
import { useStage } from "../api/stage"
import type { Kind } from "../api/types"
import { usePageView } from "../lib/traffic"
import { useActiveCharacter } from "../features/character/CharacterProvider"
import { PeriodSwitch } from "../ui/Segmented"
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
  const path = route.path === "/heat" ? "/board" : route.path
  const { params } = route
  const id = /^\/anime\/(\d+)$/.exec(path)?.[1]
  useLayoutEffect(() => {
    const page = path === "/sequel" ? "续作预测" : path === "/discover" ? "发现" :
      path === "/admin" ? "管理" : id ? "番剧详情" : "番剧热度榜"
    document.title = `AniHeat · ${page}`
  }, [path, id])
  const requested = params.get("season") || ""
  const type = params.get("type")
  const kind: Kind = type === "male" || type === "female" ? type : "anime"
  const home = path === "/"
  const explore = path === "/sequel" && ["explore", "q", "year", "quarter", "status", "sort", "page"].some(key => params.has(key))
  const showTopbar = home || path === "/discover" || (path === "/sequel" && !explore)
  const board = path === "/board"
  const period = params.get("period")
  const requestWeekly = !requested && (home ? period !== "seasonal" : board && period === "weekly")
  const stage = useStage(requested, home || board, requestWeekly ? "weekly" : "seasonal")
  const season = stage.data?.season || requested
  const seasons = stage.data?.seasons ?? []
  const weekly = stage.data?.period === "weekly"
  const boardLink = (type: Kind, quarter?: string) => query("#/board", {
    season: quarter, period: quarter ? undefined : "weekly", type, q: type === kind ? params.get("q") ?? undefined : undefined
  })
  function switchBoard(quarter?: string) {
    navigate(board ? boardLink(kind, quarter) : query("#/", { season: quarter }))
  }
  const menu = {
    season, seasons,
    onSeason: (s: string) => {
      if (s !== season) switchBoard(s === seasons[0] ? undefined : s)
    }
  }
  const periodSwitch = stage.hasWeekly && season === seasons[0] &&
    <PeriodSwitch weekly={weekly} onChange={next => {
      if (next !== weekly) switchBoard(next ? undefined : season)
    }} />
  const select = (type: Kind) => {
    if (type !== kind) navigate(boardLink(type, weekly ? undefined : season))
  }

  const page = home ? "home" : board ? kind : id ? "detail" :
    path === "/discover" || path === "/sequel" ? path.slice(1) : ""
  const charId = useActiveCharacter()
  usePageView(charId ? "character" : page, !charId && (home || board) ? stage.data?.season : undefined,
    charId ? undefined : id, !charId && weekly, charId)
  if (path === "/admin") return <Suspense fallback={<Skeleton variant="list" />}><Admin /></Suspense>

  return <MobileShell path={path} season={season} showTopbar={showTopbar} weekly={weekly} restored={route.restored}>
    <Suspense fallback={<Skeleton variant={id ? "profile" : "list"} />}>
      {home ? <StagePage menu={menu} stage={stage} periodSwitch={periodSwitch} /> :
        board ? season ? <BoardPage term={params.get("q") ?? ""}
          menu={menu} weekly={weekly} periodSwitch={periodSwitch} kind={kind} select={select} /> :
          stage.error ? <LoadError error={stage.error} retry={stage.refetch} /> : <Skeleton /> :
        path === "/discover" ? <DiscoverPage /> :
        path === "/sequel" ? <Sequel explore={explore} params={params} /> :
        id ? <Anime key={id} id={id} back={() => back()} season={requested}
          period={period === "weekly" ? "weekly" : "seasonal"} /> :
        <a className="empty" href="#/">返回热榜</a>}
    </Suspense>
  </MobileShell>
}
