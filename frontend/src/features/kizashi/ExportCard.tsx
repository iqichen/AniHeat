import { useRef, useState } from "react"
import { Download, LoaderCircle } from "lucide-react"
import type { Detail, Series } from "../../api/types"
import { formatTitle } from "../../lib/format"
import { useImageSaver } from "../../components/SaveSheet"
import { CurveChart, WindowBand } from "./CurveChart"
import { ForecastMetrics } from "./CurvePanel"
import { hasWindow, metrics, outcome, prediction, samples, type Metric } from "./forecast"

type Props = { data: Detail; series: Series | null }

// Inline the original same-origin image before rasterizing the card.
async function coverData(url?: string | null) {
  if (!url?.startsWith("/api/cover/")) return null
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), 7000)
  try {
    const response = await fetch(url, { mode: "same-origin", referrerPolicy: "no-referrer", signal: controller.signal })
    if (!response.ok) return null
    const blob = await response.blob()
    if (!/^image\/(jpeg|png|webp|avif)$/i.test(blob.type)) return null
    return await new Promise<string | null>(resolve => {
      const reader = new FileReader()
      reader.onload = () => resolve(String(reader.result))
      reader.onerror = () => resolve(null)
      reader.readAsDataURL(blob)
    })
  } catch { return null }
  finally { clearTimeout(timer) }
}

// WebKit can reject SVG foreignObject rasterization even without a remote image.
function canvasFallback({ data, series }: Props) {
  const canvas = document.createElement("canvas")
  canvas.width = 1080
  canvas.height = 1440
  const c = canvas.getContext("2d")
  if (!c) throw new Error("Canvas unavailable")
  c.scale(3, 3)
  const bg = c.createLinearGradient(0, 0, 280, 450)
  bg.addColorStop(0, "#362e50")
  bg.addColorStop(.55, "#101118")
  bg.addColorStop(1, "#123032")
  c.fillStyle = bg
  c.fillRect(0, 0, 360, 480)
  function text(value: string, x: number, y: number, font: number, color = "#f6f5fa", max = 316) {
    c!.font = "600 " + font + "px sans-serif"
    c!.fillStyle = color
    c!.fillText(value, x, y, max)
  }
  const curve = data.curve
  text("ANIHEAT   /   KIZASHI", 22, 36, 12, "#79e8d1")
  text(formatTitle(data.anime), 22, 80, 23)
  text(curve?.asOf || data.anime.startDate || "", 22, 105, 12)
  if (outcome(curve)) text(outcome(curve), 22, 152, 18)
  else (Object.keys(metrics) as Metric[]).forEach((k, i) => {
    text(metrics[k], 22 + 80*i, 145, 11, "#a2a3b2")
    text(prediction(curve, k), 22 + 80*i, 167, 16, "#79e8d1", 75)
  })
  const points = series ? samples(series) : []
  if (points.length) {
    const start = points[0].d, span = Math.max(1, points[points.length - 1].d - start)
    text("历史剩余概率", 22, 212, 12)
    c.strokeStyle = "#79e8d1"
    c.lineWidth = 2
    c.beginPath()
    for (const { d, p } of points) c.lineTo(22 + 316 * (d - start) / span, 350 - 120*p)
    c.stroke()
  }
  if (curve && hasWindow(curve)) {
    text("黄金官宣窗口   " + prediction(curve, "windowProb"), 22, 387, 15, "#f0cd92")
    text(curve.windowStart + " → " + curve.windowEnd, 22, 410, 13)
  }
  text("模型预测仅供参考", 22, 454, 11, "#a2a3b2")
  return new Promise<Blob | null>(resolve => canvas.toBlob(resolve, "image/png"))
}

export function ExportCard({ data, series }: Props) {
  const ref = useRef<HTMLDivElement>(null)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const saver = useImageSaver()
  const { anime, curve } = data
  async function save() {
    setBusy(true)
    setFailed(false)
    try {
      let blob: Blob | null = null
      try {
        const [{ toBlob }, src] = await Promise.all([import("html-to-image"), coverData(anime.coverUrl)])
        const node = ref.current
        if (!node) return
        const image = node.querySelector<HTMLElement>(".export-art")!
        if (src) image.style.backgroundImage = "url(" + src + ")"
        else image.style.display = "none"
        blob = await toBlob(node, { width: 360, pixelRatio: 3, skipFonts: true })
      } catch { /* Fall back to a native canvas below. */ }
      blob ??= await canvasFallback({ data, series })
      if (!blob) throw new Error("PNG unavailable")
      if (ref.current) saver.save(blob, "Kizashi-" + anime.bgmId + ".png")
    } catch { setFailed(true) }
    finally { setBusy(false) }
  }
  return <>
    <button className="export-button" disabled={busy} onClick={save}>
      {busy ? <LoaderCircle size={16} className="animate-spin" /> : <Download size={16} />}
      {busy ? "正在生成 PNG…" : "导出情报卡"}
    </button>
    {failed && <p role="alert">图片生成失败，请重试</p>}
    {busy && <div className="export-container" aria-hidden="true" inert>
      <div className="export-card" ref={ref}>
        <div className="export-art" />
        <div className="model-label">ANIHEAT　/　KIZASHI</div>
        <h2>{formatTitle(anime)}</h2>
        <small>{curve?.asOf || anime.startDate}</small>
        {outcome(curve) ? <p>{outcome(curve)} {curve?.announceDate}</p> : curve && <ForecastMetrics curve={curve} />}
        {!!series?.day.length && <CurveChart series={series} fixed />}
        <WindowBand curve={curve} />
        <small>续作情报卡　·　模型预测仅供参考</small>
      </div>
    </div>}
    {saver.sheet}
  </>
}
