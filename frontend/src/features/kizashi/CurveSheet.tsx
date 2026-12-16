import { ArrowRight } from "lucide-react"
import type { CurveRow, StageAnime } from "../../api/types"
import { formatTitle } from "../../lib/format"
import { animeLink } from "../../lib/router"
import BottomSheet from "../../ui/BottomSheet"
import { VideoEvidence } from "../ranking/VideoEvidence"
import { forecastLabels } from "./forecast"
import { CurvePanel } from "./CurvePanel"

export default function CurveSheet({ entry, onClose }: { entry: StageAnime | CurveRow; onClose: () => void }) {
  const curve = "curve" in entry ? entry.curve : entry
  const state = "curve" in entry ? entry.forecastState : undefined
  const fallback = state && state !== "ready" && (!curve || !["announced", "completed"].includes(state))
  return <BottomSheet title={formatTitle(entry)} onClose={onClose} className="curve-sheet">
    <div className="model-label">KIZASHI <span>续作观测{"asOf" in entry && " · " + entry.asOf}</span></div>
    {fallback && "curve" in entry ? <>
      <p className="outcome">{forecastLabels[state]}</p>
      {!!entry.topVideos.length && <VideoEvidence videos={entry.topVideos} />}
      <a className="profile-link" href="#/sequel" onClick={onClose}>查看近期黄金官宣窗口 <ArrowRight size={16} /></a>
    </> : <CurvePanel bgmId={entry.bgmId} curve={curve} />}
    {entry.bgmId && <a className="profile-link" href={animeLink(entry.bgmId)} onClick={onClose}>
      查看完整档案 <ArrowRight size={16} />
    </a>}
  </BottomSheet>
}
