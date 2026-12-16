import { lazy, Suspense, useState } from "react"
import { Activity, ChevronRight, LoaderCircle } from "lucide-react"
import type { CurveRow, StageAnime } from "../../api/types"
import { formatTitle } from "../../lib/format"
import { forecastLabels, prediction, type Metric } from "./forecast"

const CurveSheet = lazy(() => import("./CurveSheet"))

export function ProbabilityPill({ entry, stage, metric = "pRemain" }: {
  entry: CurveRow | StageAnime; stage?: boolean; metric?: Metric | "windowProb"
}) {
  const [open, setOpen] = useState(false)
  const curve = "curve" in entry ? entry.curve : entry
  const state = "curve" in entry ? entry.forecastState : undefined
  const label = state && state !== "ready" ? forecastLabels[state]
    : stage && curve?.pRemain != null ? "Kizashi · 剩余 " + (curve.pRemain * 100).toFixed(1) + "%"
    : prediction(curve, metric)
  const fallback = stage && (!curve || state !== "ready" && state !== "announced" && state !== "completed")
  return <>
    <button className="probability" aria-haspopup="dialog"
      aria-label={formatTitle(entry) + " · " + label + (fallback ? " · 查看热度来源和续作观测" : " · 查看续作曲线")} onClick={() => setOpen(true)}>
      <span><Activity size={15} /><b>{label}</b>
        {entry.bgmId && <ChevronRight size={14} />}</span>
    </button>
    {open && <Suspense fallback={<LoaderCircle size={15} className="animate-spin" />}>
      <CurveSheet entry={entry} onClose={() => setOpen(false)} />
    </Suspense>}
  </>
}
