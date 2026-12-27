import { ChevronDown } from "lucide-react"
import type { Board, Kind } from "../../api/types"
import "./board-notes.css"

type Props = { board: Board; weekly: boolean; count: number; kind: Kind }

export function BoardNotes({ board, weekly, count, kind }: Props) {
  const cutoff = typeof board.capturedAt === "string" && board.capturedAt.slice(0, 10)
  const updated = typeof board.indexedAt === "string" && board.indexedAt.slice(0, 10)
  const version = typeof board.algorithmVersion === "string" && board.algorithmVersion
  return <details className="board-notes">
    <summary>
      <span aria-live="polite">共 {count} {kind === "anime" ? "部番剧" : "位角色"}</span>
      {updated && <time dateTime={board.indexedAt ?? undefined}>{updated} 更新</time>}
      <strong>榜单说明 <ChevronDown size={14} aria-hidden /></strong>
    </summary>
    <div>
      <dl>
        {cutoff && <div><dt>计分截止</dt><dd><time dateTime={board.capturedAt ?? undefined}>{cutoff}</time></dd></div>}
        {updated && <div><dt>榜单更新</dt><dd>{updated}</dd></div>}
        {version && <div><dt>算法版本</dt><dd>{version}</dd></div>}
      </dl>
      <p>{weekly
        ? "周榜侧重近 7 天的热度，也计入更早投稿的长尾贡献。"
        : "季榜展示该季度最新一次计算的结果。历史榜单可能经过重算，与当时看到的排名有差异。"}</p>
      <p>名次和热度的涨跌来自同季、同类榜单的两次计算。若算法换版，变化也会受到计分规则的影响。</p>
    </div>
  </details>
}
