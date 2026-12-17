import { lazy, Suspense, useEffect, useState, type ReactNode } from "react"
import { Activity, ChartNoAxesColumn, Compass, Search } from "lucide-react"
import { query } from "../api/http"
import SeasonMenu, { type SeasonMenuProps } from "../ui/SeasonMenu"
import { AuraBackdrop, AuraContext } from "../features/stage/AuraBackdrop"

const SearchModal = lazy(() => import("../components/SearchModal"))

type Props = {
  path: string; menu: SeasonMenuProps; restored: boolean; children: ReactNode
}

function HomeTopbar({ menu }: Pick<Props, "menu">) {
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
      <a className="brand" href="#/"><img src="/aniheat.svg" alt="AniHeat" width="1602" height="352" /></a>
      <SeasonMenu {...menu} />
      <button className="icon" onClick={() => setSearch(true)} aria-label="全局搜索"><Search /></button>
    </header>
    {search && <Suspense fallback={<span className="audio-note" role="status">正在加载…</span>}><SearchModal close={close} /></Suspense>}
  </>
}

export default function MobileShell({ path, menu, restored, children }: Props) {
  const [cover, setCover] = useState<string | null>(null)
  const tabs = [
    { name: "热榜", href: path === "/board" && !menu.weekly ? query("#/", { season: menu.season }) : "#/",
      active: path === "/" || path === "/board", Icon: ChartNoAxesColumn },
    { name: "续作", href: "#/sequel", active: path === "/sequel", Icon: Activity },
    { name: "发现", href: "#/discover", active: path === "/discover", Icon: Compass }
  ]
  return <div className="shell max-w-[460px]">
    <AuraBackdrop url={cover} fixed />
    {path === "/" && <HomeTopbar menu={menu} />}
    <main data-restored={restored || undefined} className={path === "/" ? undefined : "page-main"}>
      <AuraContext.Provider value={setCover}>{children}</AuraContext.Provider>
    </main>
    <nav className="dock" aria-label="主导航">
      {tabs.map(({ name, href, active, Icon }) => <a key={name} href={href}
        onClick={e => { if (active && (path === "/" || location.hash === href)) { e.preventDefault(); window.scrollTo(0, 0) } }}
        aria-current={active ? "page" : undefined}><Icon size={21} strokeWidth={2} />{name}</a>)}
    </nav>
  </div>
}
