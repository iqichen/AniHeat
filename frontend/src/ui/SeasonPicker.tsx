import { useId, useLayoutEffect, useRef, useState } from "react"

const MONTHS = ["01", "04", "07", "10"]

type Props = {
  seasons: string[]
  value?: string
  onSelect: (season: string) => void
}

type WheelProps = {
  label: string
  items: string[]
  index: number
  disabled?: (index: number) => boolean
  onChange: (index: number) => void
  onMoving: (moving: boolean) => void
}

function Wheel({ label, items, index, disabled, onChange, onMoving }: WheelProps) {
  const id = useId()
  const ref = useRef<HTMLDivElement>(null)
  const initialIndex = useRef(index)
  const timer = useRef<number | undefined>(undefined)

  useLayoutEffect(() => {
    const el = ref.current!
    const align = () => el.scrollTo({ top: initialIndex.current * el.firstElementChild!.clientHeight, behavior: "instant" })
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
    const next = Math.max(0, Math.min(items.length - 1, Math.round(el.scrollTop / height)))
    timer.current = undefined
    onMoving(false)
    if (disabled?.(next)) {
      const valid = items.map((_, i) => i).filter(i => !disabled(i))
      const nearest = valid.reduce((best, i) => Math.abs(i - next) < Math.abs(best - next) ? i : best, index)
      move(nearest)
    } else onChange(next)
  }

  function scrolling() {
    onMoving(true)
    window.clearTimeout(timer.current)
    // Wait for momentum and snapping, including Safari versions without scrollend.
    timer.current = window.setTimeout(settle, 100)
  }

  function move(next: number) {
    const el = ref.current!
    scrolling()
    el.scrollTo({ top: next * el.firstElementChild!.clientHeight })
  }

  return <div className="season-wheel" ref={ref} role="listbox" tabIndex={0}
    aria-label={label} aria-activedescendant={id + "-" + index}
    onScroll={e => {
      const el = e.currentTarget
      if (timer.current !== undefined || el.scrollTop !== index * el.firstElementChild!.clientHeight) scrolling()
    }} onKeyDown={e => {
      const targets: Record<string, number> = {
        ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: items.length - 1
      }
      if (!(e.key in targets)) return
      e.preventDefault()
      const step = e.key === "ArrowDown" || e.key === "Home" ? 1 : -1
      let next = targets[e.key]
      while (next >= 0 && next < items.length && disabled?.(next)) next += step
      if (next >= 0 && next < items.length) move(next)
    }}>
    {items.map((item, i) => <div key={item} role="option" id={id + "-" + i}
      aria-selected={i === index} aria-disabled={disabled?.(i)}
      onClick={() => { if (!disabled?.(i)) move(i) }}>{item}</div>)}
  </div>
}

export default function SeasonPicker({ seasons, value, onSelect }: Props) {
  const keys = [...new Set(seasons)].filter(key => /^\d{4}-(01|04|07|10)$/.test(key)).sort().reverse()
  if (!keys.length) return null
  const initial = value && keys.includes(value) ? value : keys[0]
  return <Picker key={initial + keys.join()} seasons={keys} initial={initial} onSelect={onSelect} />
}

function Picker({ seasons, initial, onSelect }: Props & { initial: string }) {
  const years = [...new Set(seasons.map(s => s.slice(0, 4)))]
  const [year, setYear] = useState(initial.slice(0, 4))
  const [month, setMonth] = useState(MONTHS.indexOf(initial.slice(5)))
  const [yearMoving, setYearMoving] = useState(false)
  const [monthMoving, setMonthMoving] = useState(false)
  const has = (y: string, i: number) => seasons.includes(y + "-" + MONTHS[i])

  function changeYear(index: number) {
    const next = years[index]
    if (next === year) return
    const valid = MONTHS.map((_, i) => i).filter(i => has(next, i))
    setYear(next)
    setMonth(current => valid.reduce((best, i) =>
      Math.abs(i - current) < Math.abs(best - current) ? i : best))
    setMonthMoving(false)
  }

  return <div className="season-picker">
    <div className="season-wheels">
      <Wheel label="年份" items={years.map(y => y + "年")} index={years.indexOf(year)}
        onChange={changeYear} onMoving={setYearMoving} />
      <Wheel key={year} label="月份" items={MONTHS.map(m => Number(m) + "月")} index={month}
        disabled={i => !has(year, i)} onChange={setMonth} onMoving={setMonthMoving} />
    </div>
    <div className="season-actions">
      <button type="button" onClick={() => onSelect(seasons[0])}>最新季</button>
      <button type="button" disabled={yearMoving || monthMoving || !has(year, month)}
        onClick={() => onSelect(year + "-" + MONTHS[month])}>确定</button>
    </div>
  </div>
}
