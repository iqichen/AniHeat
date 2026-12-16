import { lazy, Suspense, useEffect, useState, type ReactNode } from "react"
import { Activity, AudioLines, ChartNoAxesColumn, ChevronDown, Compass, Search } from "lucide-react"
import { query } from "../api/http"
import type { Kind } from "../api/types"
import { formatSeason } from "../lib/format"
import BottomSheet from "../ui/BottomSheet"
import SeasonPicker from "../ui/SeasonPicker"

const SearchModal = lazy(() => import("../components/SearchModal"))

type Props = {
  path: string; season: string; seasons: string[]; kind: Kind
  onSeason: (season: string) => void; children: ReactNode
}

export default function MobileShell({ path, season, seasons, kind, onSeason, children }: Props) {
  const [sheet, setSheet] = useState<"season" | "search" | null>(null)
  const [scrolled, setScrolled] = useState(false)
  const close = () => setSheet(null)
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
  const tabs = [
    { name: "热榜", href: path === "/" ? "#/" : query("#/", { season, type: kind }),
      active: path === "/" || path === "/board", Icon: ChartNoAxesColumn },
    { name: "续作", href: "#/sequel", active: path === "/sequel", Icon: Activity },
    { name: "发现", href: "#/discover", active: path === "/discover", Icon: Compass }
  ]
  return <div className="shell max-w-[460px]">
    <header className={"topbar" + (scrolled ? " scrolled" : "")}>
      <a className="brand" href="#/"><AudioLines size={22} strokeWidth={2.6} />ANIHEAT</a>
      <button className="season-pill" aria-label={"切换季度 " + formatSeason(season)}
        disabled={!seasons.length} onClick={() => setSheet("season")}>
        <span>{season ? formatSeason(season) : "季度"} <ChevronDown size={14} /></span>
      </button>
      <button className="icon" onClick={() => setSheet("search")} aria-label="全局搜索"><Search /></button>
    </header>
    <main>{children}</main>
    <nav className="dock" aria-label="主导航">
      {tabs.map(({ name, href, active, Icon }) => <a key={name} href={href}
        onClick={e => { if (active && path === "/") { e.preventDefault(); window.scrollTo(0, 0) } }}
        aria-current={active ? "page" : undefined}><Icon size={21} strokeWidth={2} />{name}</a>)}
    </nav>
    {sheet === "search" && <Suspense fallback={<span className="audio-note" role="status">加载搜索…</span>}><SearchModal close={close} /></Suspense>}
    {sheet === "season" && <BottomSheet title="切换季度" onClose={close}>
      <SeasonPicker seasons={seasons} value={season} onSelect={s => {
        close()
        onSeason(s)
      }} />
    </BottomSheet>}
  </div>
}
