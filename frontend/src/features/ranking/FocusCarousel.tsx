import { useEffect, useRef, useState } from "react"
import { ChevronDown } from "lucide-react"
import { formatHeatScore, formatTitle } from "../../lib/format"
import { animeLink } from "../../lib/router"
import { useCharacter } from "../character/CharacterProvider"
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
  topScore: number
  label?: string
  active?: number
  onActiveChange?: (index: number) => void
}

export function FocusCarousel({ rows, season, topScore, label, active: controlledActive, onActiveChange }: Props) {
  const openCharacter = useCharacter()
  const stageRef = useRef<HTMLDivElement>(null)
  const [stageW, setStageW] = useState(390)
  const [innerActive, setInnerActive] = useState(0)
  const active = controlledActive ?? innerActive
  const setActive = (next: number) => {
    setInnerActive(next)
    onActiveChange?.(next)
  }
  const [evidenceOpen, setEvidenceOpen] = useState(false)
  const [dragX, setDragX] = useState(0)
  const [dragging, setDragging] = useState(false)
  const gesture = useRef<{
    startX: number
    startY: number
    lastX: number
    lastT: number
    vx: number
    lock: "x" | "y" | null
  } | null>(null)
  const suppressClick = useRef(false)
  const firstKey = rows[0] ? stageRowKey(rows[0]) : ""

  useEffect(() => {
    setInnerActive(0)
    setEvidenceOpen(false)
    setDragX(0)
    setDragging(false)
  }, [firstKey, rows.length])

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

  const dragProgress = Math.min(1, Math.abs(dragX) / (step * 0.45))
  const dir = dragX === 0 ? 0 : Math.sign(dragX)
  const targetIdx = dir < 0 ? Math.min(rows.length - 1, idxNow + 1)
    : dir > 0 ? Math.max(0, idxNow - 1)
    : idxNow
  const canInterpolate = dragging && targetIdx !== idxNow

  function go(next: number) {
    const clamped = Math.max(0, Math.min(rows.length - 1, next))
    setActive(clamped)
    setDragX(0)
    setDragging(false)
  }

  function onTouchStart(e: React.TouchEvent) {
    if (e.touches.length !== 1) return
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
    setDragging(true)
    setDragX(damped)
  }

  function resetDrag() {
    gesture.current = null
    setDragging(false)
    setDragX(0)
  }

  function onTouchEnd() {
    const g = gesture.current
    gesture.current = null
    if (!g || g.lock !== "x") {
      setDragging(false)
      setDragX(0)
      return
    }
    suppressClick.current = true
    window.setTimeout(() => { suppressClick.current = false }, 80)
    if (dragX < -34 || (dragX < -14 && g.vx < -0.32)) go(idxNow + 1)
    else if (dragX > 34 || (dragX > 14 && g.vx > 0.32)) go(idxNow - 1)
    else {
      setDragging(false)
      setDragX(0)
    }
  }

  const trackX = gutter - idxNow * step + dragX
  const sectionLabel = label ?? `第 1 至 ${rows.length} 名`

  return <section className="focus-section" aria-label={sectionLabel}>
    <div ref={stageRef} className={"focus-stage" + (dragging ? " dragging" : "")}
      onTouchStart={onTouchStart} onTouchMove={onTouchMove}
      onTouchEnd={onTouchEnd} onTouchCancel={resetDrag}>
      <div className="focus-track" style={{
        gap: `${GAP_CARDS}px`,
        transform: `translate3d(${trackX.toFixed(1)}px, 0, 0)`
      }}>
        {rows.map((row, idx) => {
          const isCurrent = idx === idxNow
          const isTarget = idx === targetIdx
          const o0 = isCurrent ? 1 : SIDE_OPACITY
          const o1 = isTarget ? 1 : SIDE_OPACITY
          const opacity = canInterpolate ? o0 + (o1 - o0) * dragProgress : o0

          const s0 = isCurrent ? 1 : SIDE_SCALE
          const s1 = isTarget ? 1 : SIDE_SCALE
          const scale = canInterpolate ? s0 + (s1 - s0) * dragProgress : s0

          const rowTitle = formatTitle(row)
          const isChar = "charRaw" in row && Boolean(row.charId)
          const animeSub = "animeRaw" in row ? row.animeRaw : ""
          const href = !isChar && row.bgmId ? animeLink(row.bgmId) : undefined
          const rawPct = topScore > 0 && row.score > 0 ? Math.min(100, (row.score / topScore) * 100) : 0

          const handleOpen = (e: React.MouseEvent) => {
            if (suppressClick.current) { e.preventDefault(); return }
            if (!isCurrent) { e.preventDefault(); go(idx); return }
            if (isChar) { e.preventDefault(); openCharacter(row, season) }
          }

          return <article key={stageRowKey(row)} className="focus-slide"
            data-active={isCurrent}
            style={{
              width: `${cardW}px`,
              opacity: Number(opacity.toFixed(3)),
              transform: `scale(${scale.toFixed(3)})`
            }}
            onClick={() => {
              if (suppressClick.current) return
              if (!isCurrent) go(idx)
            }}>
            <a className="focus-cover" href={isCurrent ? href : undefined}
              tabIndex={isCurrent ? 0 : -1}
              role={isChar ? "button" : undefined}
              aria-label={`第 ${row.rank} 名 ${rowTitle}`}
              onClick={handleOpen}>
              <Cover url={row.coverUrl} />
            </a>
            <div className="focus-meta" style={{ width: `${cardW - COVER_W - GAP_IMG_TEXT}px` }}>
              <div className="focus-head">
                <div className="focus-title-row">
                  <span className="focus-rank">{String(row.rank).padStart(2, "0")}</span>
                  <a className="focus-title" href={isCurrent ? href : undefined}
                    tabIndex={isCurrent ? 0 : -1}
                    role={isChar ? "button" : undefined}
                    onClick={handleOpen}>
                    {rowTitle}
                  </a>
                </div>
                {animeSub && <span className="focus-anime">{animeSub}</span>}
              </div>
              <div className="focus-score-row">
                <strong>{formatHeatScore(row.score)}</strong>
                <Delta value={row.rankDelta} isNew={"flags" in row && row.flags.includes("NEW")} />
              </div>
              {topScore > 0 && <span className="heat-track focus-heat" aria-hidden="true">
                <i className="heat-rest" style={{
                  width: `${rawPct.toFixed(1)}%`,
                  minWidth: row.score > 0 ? "2px" : "0"
                }} />
              </span>}
              <button type="button" className="focus-evidence-btn"
                tabIndex={isCurrent ? 0 : -1}
                aria-expanded={isCurrent && evidenceOpen}
                onClick={e => {
                  e.stopPropagation()
                  if (suppressClick.current) return
                  if (!isCurrent) { go(idx); setEvidenceOpen(true) }
                  else setEvidenceOpen(v => !v)
                }}>
                <span>B站热度明细</span>
                <ChevronDown size={13} />
              </button>
            </div>
          </article>
        })}
      </div>
    </div>

    {rows.length > 1 && <div className="focus-dots" role="tablist" aria-label={`选择${sectionLabel}`}>
      {rows.map((row, idx) => <button key={stageRowKey(row)} type="button" role="tab"
        aria-selected={idx === idxNow} aria-label={`第 ${row.rank} 名`}
        onClick={() => go(idx)}>
        <i />
      </button>)}
    </div>}

    <div className="focus-evidence-wrap">
      <div className="fold" inert={!evidenceOpen} data-open={evidenceOpen}>
        <div><VideoEvidence videos={current.topVideos} metrics={current} /></div>
      </div>
    </div>
  </section>
}
