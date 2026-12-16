export function Skeleton({ stage = false }: { stage?: boolean }) {
  return <div className="skeleton" role="status" aria-label="正在读取榜单">
    {stage && <><div className="ghost-poster" /><div className="ghost-caption" /></>}
    {Array.from({ length: 6 }, (_, i) => <div key={i} className="ghost-row" />)}
  </div>
}

export function LoadError({ error, retry }: { error: Error; retry: () => void }) {
  return <div className="empty" role="alert">{error.message}
    <button className="action-quiet" onClick={retry}>重新加载</button>
    <a className="link" href="#/">最新热榜</a>
  </div>
}
