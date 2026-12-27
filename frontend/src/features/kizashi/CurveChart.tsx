import { useId, useMemo, useState, type PointerEvent, type ReactNode } from "react"
import type { Series } from "../../api/types"
import { dateAt, nearest, samples } from "./forecast"

const left = 32, right = 306, top = 12, bottom = 132, width = 316
const y = (p: number) => bottom - p * (bottom - top)

export function CurveChart({ series, threeYear = false, children }: { series: Series; threeYear?: boolean; children?: ReactNode }) {
  const id = "fill" + useId().replace(/[^a-z0-9]/gi, "")
  const points = useMemo(() => samples(series, threeYear), [series, threeYear])
  const [index, setIndex] = useState<number | null>(null)
  const first = points[0]?.d ?? 0
  const last = points[points.length - 1]?.d ?? first
  const span = Math.max(1, last - first)
  const x = useMemo(() => (day: number) => left + (day - first) / span * (right - left), [first, span])
  const line = useMemo(() => points.map(({ d, p }) =>
    x(d).toFixed(2) + "," + y(p).toFixed(2)).join(" "), [points, x])
  if (!points.length) return <p className="curve-message">暂无历史预测曲线</p>
  const current = Math.min(index ?? points.length - 1, points.length - 1)
  const { d, p } = points[current]
  const date = dateAt(series.startDate, d)
  const days = d - (series.endDay ?? 0)
  const readout = (date ? date + " · " : "") +
    (threeYear ? (days ? `完结后 ${days} 天` : "完结日") : "第 " + d + " 天")
  const value = (p * 100).toFixed(2) + "%"
  const anchors = [
    { day: threeYear ? null : 0, label: "开播", color: "var(--color-aura)" },
    { day: series.endDay, label: "完结", color: "var(--color-gold)" },
    { day: threeYear && series.announceDay != null ? null : series.todayDay, label: "今日", color: "var(--color-kizashi)" },
    { day: series.announceDay, label: "官宣", color: "var(--color-fall)" }
  ]
  function pick(e: PointerEvent<SVGSVGElement>) {
    const rect = e.currentTarget.getBoundingClientRect()
    if (!rect.width) return
    const px = (e.clientX - rect.left) * width / rect.width
    setIndex(nearest(points, first + (px - left) / (right - left) * span))
  }
  return <><div className="curve-chart">
    <div className="curve-read"><span>{readout}</span><strong><small>{threeYear ? "此后三年" : "剩余"}</small> {value}</strong></div>
    <svg viewBox="0 0 316 146" role="slider" aria-label={threeYear ? "各时点未来三年的续作官宣概率回算" : "剩余续作概率历史"}
      tabIndex={0} aria-valuemin={0} aria-valuemax={points.length - 1}
      aria-valuenow={current} aria-valuetext={readout + " " + value}
      onKeyDown={e => {
        if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
          e.preventDefault()
          setIndex(Math.max(0, Math.min(points.length - 1, current + (e.key === "ArrowLeft" ? -1 : 1))))
        }
      }}
      onPointerDown={e => { e.currentTarget.setPointerCapture(e.pointerId); pick(e) }}
      onPointerMove={pick} onPointerLeave={e => { if (e.pointerType === "mouse") setIndex(null) }}>
      <defs><linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
        <stop stopColor="var(--color-kizashi)" stopOpacity=".28" />
        <stop offset="1" stopColor="var(--color-kizashi)" stopOpacity=".01" />
      </linearGradient></defs>
      {[0, .25, .5, .75, 1].map(t => <g key={t}>
        <text x={0} y={y(t) + 3} fontSize={9} fill="var(--color-muted)">{100*t}%</text>
        <path d={"M32 " + y(t) + "H306"} stroke="#ffffff19" />
      </g>)}
      <polygon points={x(first) + ",132 " + line + " " + x(last) + ",132"} fill={"url(#" + id + ")"} />
      {anchors.map(({ day, label, color }) => day != null && Number.isSafeInteger(day) && day >= first && day <= last &&
        <g key={label}>
          <line x1={x(day)} x2={x(day)} y1={top} y2={bottom} stroke={color} strokeDasharray="2 4" opacity=".62" />
          <circle cx={x(day)} cy={bottom + 5} r={2.5} fill={color} />
        </g>)}
      <polyline fill="none" points={line} stroke="var(--color-kizashi)" strokeWidth={2.3} strokeLinejoin="round" />
      <path d={"M" + x(d) + " 12V132 M32 " + y(p) + "H306"} stroke="#f6f5fa" opacity=".6" strokeDasharray="3 3" />
      <circle cx={x(d)} cy={y(p)} r={7} fill="#79e8d143" />
      <circle cx={x(d)} cy={y(p)} r={3.6} fill="var(--color-kizashi)" stroke="#101118" />
    </svg>
    <div className="curve-anchors">{anchors.map(({ day, label, color }) => day != null && Number.isSafeInteger(day) &&
      <div key={label}><span style={{ color }}>{label}</span>
        <small>{dateAt(series.startDate, day) || "D" + day}</small></div>)}</div>
  </div>{children}</>
}
