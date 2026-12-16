import { useEffect, useMemo, useState } from "react"
import { Check, Flower2, Leaf, Snowflake, Sun } from "lucide-react"

const QUARTERS = [
  { code: "01", name: "冬季", sub: "1 月新番", tone: "winter", Icon: Snowflake },
  { code: "04", name: "春季", sub: "4 月新番", tone: "spring", Icon: Flower2 },
  { code: "07", name: "夏季", sub: "7 月新番", tone: "summer", Icon: Sun },
  { code: "10", name: "秋季", sub: "10 月新番", tone: "autumn", Icon: Leaf }
] as const

type Props = {
  seasons: string[]
  value?: string
  onSelect: (season: string) => void
}

export default function SeasonPicker({ seasons, value, onSelect }: Props) {
  const { years, available } = useMemo(() => {
    const set = new Set(seasons)
    const list = [...new Set(seasons.map(s => s.slice(0, 4)).filter(Boolean))].sort().reverse()
    return { years: list, available: set }
  }, [seasons])

  const initialYear = (value && years.includes(value.slice(0, 4)) ? value.slice(0, 4) : years[0]) ?? ""
  const [year, setYear] = useState(initialYear)

  useEffect(() => {
    if (value) {
      const next = value.slice(0, 4)
      if (years.includes(next)) setYear(next)
    }
  }, [value, years])

  const activeYear = years.includes(year) ? year : (years[0] ?? "")

  if (!years.length) return null

  return <div className="season-picker">
    <div className="year-rail" role="tablist" aria-label="选择年份">
      {years.map(y => <button key={y} type="button" role="tab"
        aria-selected={y === activeYear} onClick={() => setYear(y)}>{y}</button>)}
    </div>
    <div className="quarter-grid" role="tabpanel" aria-label={activeYear + " 年季度"}>
      {QUARTERS.map(({ code, name, sub, tone, Icon }) => {
        const key = `${activeYear}-${code}`
        const exists = available.has(key)
        const active = key === value
        return <button key={key} type="button" className={`quarter-card tone-${tone}`}
          disabled={!exists} aria-pressed={active}
          onClick={() => exists && onSelect(key)}>
          <span className="quarter-head">
            <Icon size={17} strokeWidth={1.9} />
            {active ? <Check size={15} className="quarter-check" /> :
              !exists && <span className="quarter-none">暂无</span>}
          </span>
          <strong>{name}</strong>
          <small>{exists ? sub : "尚未收录"}</small>
        </button>
      })}
    </div>
  </div>
}
