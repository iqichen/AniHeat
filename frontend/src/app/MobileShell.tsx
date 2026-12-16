import { lazy, Suspense, useEffect, useState, type ReactNode } from "react"
import { Activity, AudioLines, ChartNoAxesColumn, Compass, Search } from "lucide-react"
import { query } from "../api/http"
import type { Kind } from "../api/types"
import SeasonMenu from "../ui/SeasonMenu"
import { AuraBackdrop, AuraContext } from "../features/stage/AuraBackdrop"

const SearchModal = lazy(() => import("../components/SearchModal"))

type Props = {
  path: string; season: string; seasons: string[]; kind: Kind
  onSeason: (season: string) => void; children: ReactNode
}

function HomeTopbar({ season, seasons, onSeason }: Pick<Props, "season" | "seasons" | "onSeason">) {
  const [search, setSearch] = useState(false)
  const [scrolled, setScrolled] = useState(false)
  const close = () => setSearch(false)
  useEffect(() => {
    const sync = () => setScrolled(window.scrollY > 24)
    sync()
    window.addEventListener("scroll", sync, { passive: true })
    window.addEventListener("hashchange", close)
    return () => {
      window.removeEventListener("scroll", sync)
      window.removeEventListener("hashchange", close)
    }
  }, [])
  return <>
    <header className={"topbar" + (scrolled ? " scrolled" : "")}>
      <a className="brand" href="#/"><AudioLines size={22} strokeWidth={2.6} />ANIHEAT</a>
      <SeasonMenu season={season} seasons={seasons} onSeason={onSeason} />
      <button className="icon" onClick={() => setSearch(true)} aria-label="全局搜索"><Search /></button>
    </header>
    {search && <Suspense fallback={<span className="audio-note" role="status">加载搜索…</span>}><SearchModal close={close} /></Suspense>}
  </>
}

export default function MobileShell({ path, season, seasons, kind, onSeason, children }: Props) {
  const [cover, setCover] = useState<string | null>(null)
  const tabs = [
    { name: "热榜", href: path === "/" ? "#/" : query("#/", { season, type: kind }),
      active: path === "/" || path === "/board", Icon: ChartNoAxesColumn },
    { name: "续作", href: "#/sequel", active: path === "/sequel", Icon: Activity },
    { name: "发现", href: "#/discover", active: path === "/discover", Icon: Compass }
  ]
  return <div className="shell max-w-[460px]">
    <AuraBackdrop url={cover} fixed />
    {path === "/" && <HomeTopbar season={season} seasons={seasons} onSeason={onSeason} />}
    <main className={path === "/" ? undefined : "page-main"}>
      <AuraContext.Provider value={setCover}>{children}</AuraContext.Provider>
    </main>
    <nav className="dock" aria-label="主导航">
      {tabs.map(({ name, href, active, Icon }) => <a key={name} href={href}
        onClick={e => { if (active && path === "/") { e.preventDefault(); window.scrollTo(0, 0) } }}
        aria-current={active ? "page" : undefined}><Icon size={21} strokeWidth={2} />{name}</a>)}
    </nav>
  </div>
}
