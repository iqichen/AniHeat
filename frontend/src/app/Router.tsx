import { lazy, Suspense } from "react"
import { back, navigate, useRoute } from "../lib/router"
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
  const boardLink = (type: Kind, quarter?: string) => query("#/board", {
    season: quarter, period: quarter ? undefined : "weekly", type, q: params.get("q") ?? undefined
  })
  const menu = {
    season, seasons: stage.data?.seasons ?? [], weekly, hasWeekly: stage.data?.hasWeekly,
    onWeekly: () => navigate(board ? boardLink(kind) : "#/"),
    onSeason: (s: string) => navigate(board ? boardLink(kind, s) : query("#/", { season: s }))
  }
  const select = (type: Kind) => {
    if (type !== kind) navigate(boardLink(type, weekly ? undefined : season))
  }

  return <MobileShell path={path} menu={menu} restored={route.restored}>
    <Suspense fallback={<Skeleton variant={id ? "profile" : "list"} />}>
      {home ? <StagePage stage={stage} /> :
        board ? season ? <BoardPage term={params.get("q") ?? ""}
          menu={menu} kind={kind} select={select} /> :
          stage.error ? <LoadError error={stage.error} retry={stage.refetch} /> : <Skeleton /> :
        path === "/discover" ? <DiscoverPage /> :
        path === "/sequel" ? <Sequel params={params} /> :
        id ? <Anime key={id} id={id} back={() => back()} /> :
        path === "/admin" ? <Admin /> : <a className="empty" href="#/">返回热榜</a>}
    </Suspense>
  </MobileShell>
}
