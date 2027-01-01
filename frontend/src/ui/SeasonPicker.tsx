import { useId, useLayoutEffect, useRef, useState } from "react"

const MONTHS = ["01", "04", "07", "10"]

type Props = {
  seasons: string[]
  value?: string
  part?: "year" | "month"
  onSelect: (season: string) => void
}

type WheelProps = {
  label: string
  items: string[]
  index: number
  disabled?: (index: number) => boolean
  onChange: (index: number) => void
  singleColumn?: boolean
  onMoving: (moving: boolean) => void
}

function Wheel({ label, items, index, disabled, onChange, onMoving, singleColumn }: WheelProps) {
  const id = useId()
  const ref = useRef<HTMLDivElement>(null)
  const n = items.length
  const loop = n > 1
  const copies = loop ? (n <= 4 ? 9 : 5) : 1
  const mid = Math.floor(copies / 2)
  const midSlot = (i: number) => mid * n + i
  const mod = (slot: number) => ((slot % n) + n) % n

  const [activeSlot, setActiveSlot] = useState(() => midSlot(index))
  const slotRef = useRef(activeSlot)
  const suppress = useRef(false)
  const timer = useRef<number | undefined>(undefined)

  const syncSlot = (slot: number) => {
    slotRef.current = slot
    setActiveSlot(slot)
  }

  const jumpInstant = (slot: number) => {
    const el = ref.current
    if (!el || !el.firstElementChild) return
    suppress.current = true
    el.scrollTo({ top: slot * el.firstElementChild.clientHeight, behavior: "instant" })
    syncSlot(slot)
    requestAnimationFrame(() => { suppress.current = false })
  }

  useLayoutEffect(() => {
    const el = ref.current!
    const align = () => jumpInstant(midSlot(index))
    // The parent dialog calls showModal after its children mount.
    if (el.clientHeight) align()
    else {
      const frame = requestAnimationFrame(align)
      return () => cancelAnimationFrame(frame)
    }
  }, [])

  useLayoutEffect(() => () => window.clearTimeout(timer.current), [])

  function settle() {
    const el = ref.current!
    const height = el.firstElementChild!.clientHeight
    const total = copies * n
    const raw = Math.max(0, Math.min(total - 1, Math.round(el.scrollTop / height)))
    const next = mod(raw)
    timer.current = undefined
    onMoving(false)
    if (disabled?.(next)) {
      let target = midSlot(index)
      for (let d = 1; d < n; d++) {
        if (!disabled(mod(raw + d))) { target = raw + d; break }
        if (!disabled(mod(raw - d))) { target = raw - d; break }
      }
      moveToSlot(target)
      return
    }
    const centered = midSlot(next)
    if (loop && raw !== centered) jumpInstant(centered)
    else syncSlot(raw)
    if (!singleColumn && next !== index) onChange(next)
  }

  function scrolling() {
    onMoving(true)
    window.clearTimeout(timer.current)
    // Wait for momentum and snapping, including Safari versions without scrollend.
    timer.current = window.setTimeout(settle, 100)
  }

  function moveToSlot(targetSlot: number) {
    const el = ref.current!
    const total = copies * n
    const clamped = Math.max(0, Math.min(total - 1, targetSlot))
    syncSlot(clamped)
    scrolling()
    el.scrollTo({ top: clamped * el.firstElementChild!.clientHeight })
  }

  const slots = Array.from({ length: copies * n }, (_, slot) => ({
    slot,
    copy: Math.floor(slot / n),
    real: slot % n,
    label: items[slot % n],
  }))

  return <div className="season-wheel" ref={ref} role="listbox" tabIndex={0}
    aria-label={label} aria-activedescendant={id + "-" + mod(activeSlot)}
    onScroll={e => {
      if (suppress.current) return
      const el = e.currentTarget
      const height = el.firstElementChild!.clientHeight
      if (timer.current !== undefined || Math.abs(el.scrollTop - slotRef.current * height) > 1) {
        if (singleColumn && height) syncSlot(Math.max(0, Math.min(slots.length - 1, Math.round(el.scrollTop / height))))
        scrolling()
      }
    }} onKeyDown={e => {
      if (singleColumn && e.key === "Enter") {
        e.preventDefault()
        const current = mod(slotRef.current)
        if (!disabled?.(current)) onChange(current)
        return
      }
      if (e.key !== "ArrowUp" && e.key !== "ArrowDown" && e.key !== "Home" && e.key !== "End") return
      e.preventDefault()
      if (e.key === "Home" || e.key === "End") {
        const step = e.key === "Home" ? 1 : -1
        let i = e.key === "Home" ? 0 : n - 1
        while (i >= 0 && i < n && disabled?.(i)) i += step
        if (i >= 0 && i < n) moveToSlot(midSlot(i))
        return
      }
      const step = e.key === "ArrowDown" ? 1 : -1
      for (let d = 1; d <= n; d++) {
        const cand = slotRef.current + step * d
        if (!loop && (cand < 0 || cand >= n)) break
        if (!disabled?.(mod(cand))) { moveToSlot(cand); break }
      }
    }}>
    {slots.map(({ slot, copy, real, label: text }) => <div
      key={slot}
      role="option"
      id={copy === mid ? id + "-" + real : undefined}
      aria-hidden={copy !== mid || undefined}
      aria-selected={slot === activeSlot}
      aria-disabled={disabled?.(real)}
      onClick={() => { if (!disabled?.(real)) singleColumn ? onChange(real) : moveToSlot(slot) }}>{text}</div>)}
  </div>
}

export default function SeasonPicker({ seasons, value, onSelect, part }: Props) {
  const keys = [...new Set(seasons)].filter(key => /^\d{4}-(01|04|07|10)$/.test(key)).sort().reverse()
  if (!keys.length) return null
  const initial = value && keys.includes(value) ? value : keys[0]
  return <Picker part={part} key={initial + keys.join()} seasons={keys} initial={initial} onSelect={onSelect} />
}

function Picker({ seasons, initial, onSelect, part }: Props & { initial: string }) {
  const years = [...new Set(seasons.map(s => s.slice(0, 4)))]
  const [year, setYear] = useState(initial.slice(0, 4))
  const [month, setMonth] = useState(MONTHS.indexOf(initial.slice(5)))
  const [yearMoving, setYearMoving] = useState(false)
  const [monthMoving, setMonthMoving] = useState(false)
  const has = (y: string, i: number) => seasons.includes(y + "-" + MONTHS[i])

  function changeYear(index: number) {
    const next = years[index]
    if (!part && next === year) return
    const valid = MONTHS.map((_, i) => i).filter(i => has(next, i))
    const nearest = valid.reduce((best, i) =>
      Math.abs(i - month) < Math.abs(best - month) ? i : best)
    if (part) return onSelect(next + "-" + MONTHS[nearest])
    setYear(next)
    setMonth(nearest)
    setMonthMoving(false)
  }

  return <div className="season-picker">
    <div className="season-wheels">
      {part !== "month" && <Wheel singleColumn={!!part} label="年份" items={years.map(y => y + "年")} index={years.indexOf(year)}
        onChange={changeYear} onMoving={setYearMoving} />}
      {part !== "year" && <Wheel singleColumn={!!part} key={year} label="月份" items={MONTHS.map(m => Number(m) + "月")} index={month}
        disabled={i => !has(year, i)} onChange={part ? i => onSelect(year + "-" + MONTHS[i]) : setMonth}
        onMoving={setMonthMoving} />}
    </div>
    {!part && <div className="season-actions">
      <button type="button" onClick={() => onSelect(seasons[0])}>最新季</button>
      <button type="button" disabled={yearMoving || monthMoving || !has(year, month)}
        onClick={() => onSelect(year + "-" + MONTHS[month])}>确定</button>
    </div>}
  </div>
}
