import { lazy, Suspense, useState } from "react"
import { Activity, ChevronRight, LoaderCircle } from "lucide-react"
import type { CurveRow } from "../../api/types"
import { formatTitle } from "../../lib/format"
import { prediction, type Metric } from "./forecast"

const CurveSheet = lazy(() => import("./CurveSheet"))

export function ProbabilityPill({ entry, metric = "pRemain" }: {
  entry: CurveRow; metric?: Metric
}) {
  const [open, setOpen] = useState(false)
  const label = prediction(entry, metric)
  return <>
    <button className="probability" aria-haspopup="dialog"
      aria-label={formatTitle(entry) + " · " + label + " · 查看续作曲线"} onClick={() => setOpen(true)}>
      <span><Activity size={15} /><b>{label}</b>
        <ChevronRight size={14} aria-hidden /></span>
    </button>
    {open && <Suspense fallback={<LoaderCircle size={15} className="loading-icon" role="status" aria-label="正在加载…" />}>
      <CurveSheet entry={entry} onClose={() => setOpen(false)} />
    </Suspense>}
  </>
}
