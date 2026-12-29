import { useEffect, useRef, useState } from "react"
import { ChevronDown } from "lucide-react"
import { formatHeatScore, formatTitle } from "../../lib/format"
import { isBlocked } from "./evidence"
import type { Period } from "../../api/types"
import { animeLink, useEntryState } from "../../lib/router"
import { useCharacter } from "../character/CharacterProvider"
import { MeterFill } from "../../ui/MeterFill"
import { Cover } from "../../ui/Cover"
import { stageRowKey, type StageRow } from "../stage/PodiumStage"
import { Delta } from "./TopTen"
import { VideoEvidence } from "./VideoEvidence"

const COVER_W = 60
const GAP_IMG_TEXT = 14
const GAP_CARDS = 16
const PEEK_W = 60
const SIDE_SCALE = 0.88
const SIDE_OPACITY = 0.44

type Props = {
  rows: StageRow[]
  season: string
  period: Period
  topScore: number
  label?: string
  active: number
  onActiveChange: (index: number) => void
}

export function FocusCarousel({ rows, season, period, topScore, label, active, onActiveChange }: Props) {
  const openCharacter = useCharacter()
  const stageRef = useRef<HTMLDivElement>(null)
  const [stageW, setStageW] = useState(390)
  const track = useRef<HTMLDivElement>(null)
  const frame = useRef(0)
  const dragX = useRef(0)
  const [evidenceOpen, setEvidenceOpen] = useEntryState("evidence:" + label, false)
  const [mounted, setMounted] = useState(evidenceOpen)
  const gesture = useRef<{
    startX: number
    startY: number
    lastX: number
    lastT: number
    vx: number
    lock: "x" | "y" | null
  } | null>(null)
  const suppressUntil = useRef(0)
  useEffect(() => () => cancelAnimationFrame(frame.current), [])

  useEffect(() => {
    const el = stageRef.current
    if (!el) return
    const sync = () => {
      if (el.clientWidth > 0) setStageW(el.clientWidth)
    }
    sync()
    if (typeof ResizeObserver === "undefined") return
    const ro = new ResizeObserver(sync)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  if (!rows.length) return null
  const idxNow = Math.min(active, rows.length - 1)
  const current = rows[idxNow]
  const gutter = stageW <= 360 ? 14 : 20
  const step = Math.max(220, stageW - gutter - PEEK_W)
  const cardW = step - GAP_CARDS

  function paintDrag() {
    frame.current = 0
    const el = track.current
    if (!el) return
    const dx = dragX.current
    const target = idxNow - Math.sign(dx)
    const progress = target < 0 || target >= rows.length ? 0 : Math.min(1, Math.abs(dx) / (step * .45))
    el.style.setProperty("--drag", dx + "px")
    for (const i of [idxNow - 1, idxNow, idxNow + 1]) {
      const card = el.children[i] as HTMLElement | undefined
      if (!card) continue
      const amount = i === idxNow ? 1 - progress : i === target ? progress : 0
      card.style.setProperty("--opacity", String(SIDE_OPACITY + (1 - SIDE_OPACITY) * amount))
      card.style.setProperty("--scale", String(SIDE_SCALE + (1 - SIDE_SCALE) * amount))
    }
  }

  function go(next: number) {
    onActiveChange(Math.max(0, Math.min(rows.length - 1, next)))
  }

  function onTouchStart(e: React.TouchEvent) {
    if (e.touches.length !== 1) return resetDrag()
    const t = e.touches[0]
    const now = Date.now()
    gesture.current = { startX: t.clientX, startY: t.clientY, lastX: t.clientX, lastT: now, vx: 0, lock: null }
  }

  function onTouchMove(e: React.TouchEvent) {
    const g = gesture.current
    if (!g || e.touches.length !== 1) return
    const t = e.touches[0]
    const dx = t.clientX - g.startX
    const dy = t.clientY - g.startY
    if (!g.lock) {
      if (Math.abs(dx) < 6 && Math.abs(dy) < 6) return
      g.lock = Math.abs(dx) >= Math.abs(dy) ? "x" : "y"
    }
    if (g.lock !== "x") return
    const now = Date.now()
    const dt = now - g.lastT
    if (dt > 0) {
      const instant = (t.clientX - g.lastX) / dt
      g.vx = g.vx * 0.4 + instant * 0.6
      g.lastX = t.clientX
      g.lastT = now
    }
    const atEdge = (idxNow === 0 && dx > 0) || (idxNow === rows.length - 1 && dx < 0)
    const damped = atEdge ? Math.sign(dx) * 32 * (1 - Math.exp(-Math.abs(dx) / 90)) : dx
    dragX.current = damped
    stageRef.current?.classList.add("dragging")
    if (!frame.current) frame.current = requestAnimationFrame(paintDrag)
  }

  function resetDrag() {
    gesture.current = null
    cancelAnimationFrame(frame.current)
    frame.current = 0
    dragX.current = 0
    stageRef.current?.classList.remove("dragging")
    const el = track.current
    if (!el) return
    el.style.removeProperty("--drag")
    for (const card of el.querySelectorAll<HTMLElement>(".focus-slide")) {
      card.style.removeProperty("--opacity")
      card.style.removeProperty("--scale")
    }
  }

  function onTouchEnd() {
    const g = gesture.current
    const dx = dragX.current
    if (g?.lock !== "x") { gesture.current = null; return }
    resetDrag()
    suppressUntil.current = Date.now() + 80
    if (dx < -34 || (dx < -14 && g.vx < -.32)) go(idxNow + 1)
    else if (dx > 34 || (dx > 14 && g.vx > .32)) go(idxNow - 1)
  }

  const trackX = gutter - idxNow * step
  const sectionLabel = label ?? `第 1 至 ${rows.length} 名`

  return <section className="focus-section" aria-label={sectionLabel}>
    <div ref={stageRef} className="focus-stage"
      onTouchStart={onTouchStart} onTouchMove={onTouchMove}
      onTouchEnd={onTouchEnd} onTouchCancel={resetDrag}>
      <div ref={track} className="focus-track" style={{
        gap: `${GAP_CARDS}px`,
        transform: `translate3d(calc(${trackX}px + var(--drag, 0px)), 0, 0)`
      }}>
        {rows.map((row, idx) => {
          const isCurrent = idx === idxNow
          const rowTitle = formatTitle(row)
          const isChar = "charRaw" in row && Boolean(row.charId)
          const animeSub = "animeRaw" in row ? row.animeRaw : ""
          const href = !isChar && row.bgmId ? animeLink(row.bgmId, season, period) : undefined
          const Target = isChar ? "button" : href && isCurrent ? "a" : "span"
          const handleOpen = (e: React.MouseEvent) => {
            if (Date.now() < suppressUntil.current) { e.preventDefault(); return }
            if (!isCurrent) { e.preventDefault(); e.stopPropagation(); go(idx); return }
            if (isChar) { e.preventDefault(); openCharacter(row, season, period) }
          }

          return <article key={stageRowKey(row)} className="focus-slide"
            data-active={isCurrent} aria-hidden={!isCurrent}
            style={{
              width: `${cardW}px`,
              opacity: `var(--opacity, ${isCurrent ? 1 : SIDE_OPACITY})`,
              transform: `scale(var(--scale, ${isCurrent ? 1 : SIDE_SCALE}))`
            }}
            onClick={() => {
              if (Date.now() < suppressUntil.current) return
              if (!isCurrent) go(idx)
            }}>
            <Target className="focus-cover" href={isCurrent ? href : undefined}
              tabIndex={isCurrent && (isChar || href) ? 0 : -1}
              aria-haspopup={isChar ? "dialog" : undefined}
              aria-label={`第 ${row.rank} 名 ${rowTitle}`}
              onClick={handleOpen}>
              <Cover url={row.coverUrl} />
            </Target>
            <div className="focus-meta" style={{ width: `${cardW - COVER_W - GAP_IMG_TEXT}px` }}>
              <div className="focus-head">
                <div className="focus-title-row">
                  <span className="focus-rank">{String(row.rank).padStart(2, "0")}</span>
                  <Target className="focus-title" href={isCurrent ? href : undefined}
                    tabIndex={isCurrent && (isChar || href) ? 0 : -1}
                    aria-haspopup={isChar ? "dialog" : undefined}
                    onClick={handleOpen}>
                    {rowTitle}
                  </Target>
                </div>
                {animeSub && <span className="focus-anime">{animeSub}</span>}
              </div>
              <div className="focus-score-row">
                {isBlocked(row) ? <span className="blocked-label">B站屏蔽</span> : <strong>{formatHeatScore(row.score)}</strong>}
                {period === "weekly" && <Delta value={row.rankDelta} isNew={"flags" in row && Array.isArray(row.flags) && row.flags.includes("NEW")} />}
              </div>
              {row.score != null && topScore > 0 && <span className="heat-track focus-heat" aria-hidden="true">
                <MeterFill value={row.score} max={topScore} />
              </span>}
              <button type="button" className="focus-evidence-btn"
                tabIndex={isCurrent ? 0 : -1}
                aria-expanded={isCurrent && evidenceOpen}
                onClick={e => {
                  e.stopPropagation()
                  if (Date.now() < suppressUntil.current) return
                  setMounted(true)
                  if (!isCurrent) { go(idx); setEvidenceOpen(true) }
                  else setEvidenceOpen(v => !v)
                }}>
                <span>{isBlocked(row) ? "补录说明" : "B 站热度明细"}</span>
                <ChevronDown size={13} />
              </button>
            </div>
          </article>
        })}
      </div>
    </div>

    {rows.length > 1 && <div className="focus-dots" role="group" aria-label={`选择${sectionLabel}`}>
      {rows.map((row, idx) => <button key={stageRowKey(row)} type="button"
        aria-pressed={idx === idxNow} aria-label={`第 ${row.rank} 名`}
        onClick={() => go(idx)}>
        <i />
      </button>)}
    </div>}

    <div className="focus-evidence-wrap">
      <div className="fold" inert={!evidenceOpen} data-open={evidenceOpen}>
        <div>{(mounted || evidenceOpen) && <VideoEvidence videos={current.topVideos} metrics={current} period={period} />}</div>
      </div>
    </div>
  </section>
}
