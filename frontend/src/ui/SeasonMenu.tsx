import { useId, useLayoutEffect, useRef, useState } from "react"
import { ChevronDown } from "lucide-react"
import { formatSeason } from "../lib/format"
import SeasonPicker from "./SeasonPicker"

export type SeasonMenuProps = {
  season: string
  seasons: string[]
  onSeason: (season: string) => void
  weekly?: boolean
  hasWeekly?: boolean
  onWeekly?: () => void
  align?: "right" | "left"
}

export default function SeasonMenu({
  season, seasons, onSeason, weekly = false, hasWeekly, onWeekly, align = "right"
}: SeasonMenuProps) {
  const label = weekly ? "近 7 天" : season ? formatSeason(season) : "季度"
  const action = onWeekly ? "切换时间范围" : "切换季度"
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
      const menu = dialog.querySelector<HTMLElement>(".season-dropdown")!
      const edge = align === "right" ? rect.right - menu.offsetWidth : rect.left
      const below = rect.bottom + 6
      const top = below + menu.offsetHeight <= dialog.clientHeight - 8
        ? below : rect.top - menu.offsetHeight - 6
      dialog.style.setProperty("--menu-top", Math.max(8, top) + "px")
      dialog.style.setProperty("--menu-edge", Math.max(8, Math.min(edge, dialog.clientWidth - menu.offsetWidth - 8)) + "px")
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
    <button type="button" className="season-pill" aria-label={action + " " + label}
      aria-expanded={expanded} aria-haspopup="dialog" aria-controls={expanded ? id : undefined}
      disabled={!seasons.length && !(onWeekly && hasWeekly)} onClick={() => setExpanded(true)}>
      <span ref={pill}>{weekly && <i className="weekly-dot" aria-hidden />}{label} <ChevronDown aria-hidden size={14} /></span>
    </button>
    {expanded && <dialog ref={dropdown} id={id} className="season-backdrop"
      aria-label={action} onCancel={close}
      onClick={e => { if (e.target === e.currentTarget) close() }}>
      <div className="season-dropdown">
        {onWeekly && <button type="button" className="season-weekly" aria-pressed={weekly}
          disabled={hasWeekly === false} onClick={() => { close(); onWeekly() }}>
          {hasWeekly === false ? "近 7 天 · 暂未生成" : <><span>近 7 天</span><small>每日 04:00</small></>}
        </button>}
        <SeasonPicker seasons={seasons} value={season} onSelect={s => {
          close()
          onSeason(s)
        }} />
      </div>
    </dialog>}
  </>
}
