import type { Board, Kind } from "../../api/types"
import "./board-notes.css"

type Props = { board: Board; count: number; kind: Kind }

export function BoardNotes({ board, count, kind }: Props) {
  const updated = (board.indexedAt || board.capturedAt)?.slice(0, 10)
  return <div className="board-notes">
    <span aria-live="polite">共 {count} {kind === "anime" ? "部番剧" : "位角色"}</span>
    {updated && <time dateTime={updated}>{updated} 更新</time>}
  </div>
}
