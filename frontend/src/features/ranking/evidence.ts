import type { TopVideo } from "../../api/types"

export type EvidenceMetrics = {
  seasonPct?: number | null; historyPct?: number | null
  videoCount?: number | null; upCount?: number | null; score?: number | null
  rankDelta?: number | null; scoreChangePct?: number | null; flags?: string[]
  charId?: number | null
}

export function isBlocked(row?: { flags?: string[] }) {
  return row?.flags?.includes("BILI_BLOCKED") === true
}

// Shares come from the scoring run and already use the entry's full score.
// A score with a single contributor can yield 1.0000000000000002.
function share(value: number) {
  return Number.isFinite(value) && value >= 0 && value <= 1 + 1e-9 ? Math.min(value, 1) : null
}

// Bilibili supplies Unix seconds. Match the board's UTC+8 date in every browser.
export function postedOn(seconds: number) {
  if (!Number.isSafeInteger(seconds) || seconds <= 0 || seconds >= 1e11) return null
  return new Date((seconds + 8 * 3600) * 1000).toISOString().slice(0, 10)
}

export function videoSummary(videos?: TopVideo[] | null) {
  const seen = new Set<string>()
  const clips: (TopVideo & { share: number | null; date: string | null })[] = []
  if (Array.isArray(videos)) {
    for (const video of videos) {
      const bvid = typeof video?.bvid === "string" ? video.bvid.trim() : ""
      if (!/^BV[0-9a-z]+$/i.test(bvid) || seen.has(bvid)) continue
      seen.add(bvid)
      const title = typeof video.title === "string" ? video.title.trim() : ""
      const author = typeof video.author === "string" ? video.author.trim() : ""
      clips.push({ ...video, bvid, title: title || bvid, author: author || "未知",
        share: share(video.contribPct), date: postedOn(video.pubdate) })
      if (clips.length === 3) break
    }
  }
  const total = clips.length && clips.every(v => v.share !== null)
    ? share(clips.reduce((sum, v) => sum + (v.share ?? 0), 0)) : null
  const ranked = clips.length > 0 && clips.every((v, i) => v.position === i + 1)
  return { clips, total, ranked }
}

export function emptyReason(metrics: EvidenceMetrics) {
  if (metrics.videoCount === 0) {
    if (metrics.charId && (metrics.score ?? 0) > 0) {
      return "暂无独立投稿明细。部分与作品同名的角色按作品热度折算。"
    }
    return "本次未收录相关投稿。"
  }
  if (metrics.score === 0 && (metrics.videoCount ?? 0) > 0) return "本次没有计入热度的投稿。"
  return "本次未保留可查看的投稿明细。"
}

export function rankChange({ rankDelta, scoreChangePct, flags }: EvidenceMetrics) {
  const rank = rankDelta != null && Number.isSafeInteger(rankDelta) ? rankDelta : null
  // scoreChangePct is already expressed as a percent, unlike contribPct.
  const change = scoreChangePct != null && Number.isFinite(scoreChangePct)
    ? scoreChangePct : null
  const isNew = Array.isArray(flags) && flags.includes("NEW")
  const rankText = rank === null ? isNew ? "新上榜" : null
    : rank === 0 ? "名次持平" : (rank > 0 ? "上升 " : "下降 ") + Math.abs(rank) + " 名"
  const scoreText = change === null ? null
    : change !== 0 && Math.abs(change) < 0.1 ? (change > 0 ? "热度微升" : "热度微降") + "（<0.1%）"
    : "热度 " + (change > 0 ? "+" : "") + change.toFixed(1) + "%"
  return { rank, change, rankText, scoreText }
}
