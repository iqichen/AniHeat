import { useId, useLayoutEffect, useRef, useState } from "react"
import { ChevronDown } from "lucide-react"
import { formatSeason } from "../lib/format"
import SeasonPicker from "./SeasonPicker"

type Props = {
  season: string
  seasons: string[]
  onSeason: (season: string) => void
  align?: "right" | "left"
}

export default function SeasonMenu({ season, seasons, onSeason, align = "right" }: Props) {
  const id = useId()
  const pill = useRef<HTMLSpanElement>(null)
  const dropdown = useRef<HTMLDialogElement>(null)
  const [expanded, setExpanded] = useState(false)
  const close = () => setExpanded(false)

  useLayoutEffect(() => {
    const dialog = dropdown.current
    const anchor = pill.current
    if (!expanded || !dialog || !anchor) return
    const position = () => {
      const rect = anchor.getBoundingClientRect()
      dialog.style.setProperty("--menu-top", rect.bottom + 6 + "px")
      dialog.style.setProperty("--menu-edge", rect[align] + "px")
    }
    dialog.showModal()
    position()
    window.addEventListener("resize", position)
    window.addEventListener("scroll", position, { passive: true })
    window.addEventListener("hashchange", close)
    return () => {
      window.removeEventListener("resize", position)
      window.removeEventListener("scroll", position)
      window.removeEventListener("hashchange", close)
      dialog.close()
    }
  }, [expanded, align])

  return <>
    <button type="button" className="season-pill" aria-label={"切换季度 " + formatSeason(season)}
      aria-expanded={expanded} aria-haspopup="dialog" aria-controls={expanded ? id : undefined}
      disabled={!seasons.length} onClick={() => setExpanded(true)}>
      <span ref={pill}>{season ? formatSeason(season) : "季度"} <ChevronDown aria-hidden size={14} /></span>
    </button>
    {expanded && <dialog ref={dropdown} id={id} className="season-backdrop"
      aria-label="切换季度" onCancel={close}
      onClick={e => { if (e.target === e.currentTarget) close() }}>
      <div className="season-dropdown" data-align={align}>
        <SeasonPicker seasons={seasons} value={season} onSelect={s => {
          close()
          onSeason(s)
        }} />
      </div>
    </dialog>}
  </>
}
