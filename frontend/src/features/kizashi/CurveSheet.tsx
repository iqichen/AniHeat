import { ArrowRight } from "lucide-react"
import type { CurveRow } from "../../api/types"
import { formatTitle } from "../../lib/format"
import { animeLink } from "../../lib/router"
import BottomSheet from "../../ui/BottomSheet"
import { CurvePanel } from "./CurvePanel"

export default function CurveSheet({ entry, onClose }: { entry: CurveRow; onClose: () => void }) {
  const id = entry.bgmId
  const hasDetail = id != null && id > 0 && Number.isSafeInteger(id)
  return <BottomSheet title={formatTitle(entry)} onClose={onClose} className="curve-sheet">
    <div className="model-label">KIZASHI <span>续作预测{entry.asOf && " · " + entry.asOf}</span></div>
    <CurvePanel bgmId={entry.bgmId} curve={entry} />
    <a className="sheet-link" href={hasDetail ? animeLink(id) : "#/sequel"} onClick={onClose}>
      {hasDetail ? "查看番剧详情" : "查看续作预测"} <ArrowRight size={16} />
    </a>
  </BottomSheet>
}
