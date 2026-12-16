type Variant = "stage" | "list" | "profile"

function GhostRow() {
  return <div className="ghost-row"><i /><div><i /><i /></div><i /></div>
}

export function Skeleton({ variant = "list" }: { variant?: Variant }) {
  return <div className={"skeleton skeleton-" + variant} role="status" aria-label="正在加载…">
    {variant === "stage" ? [0, 1].map(index =>
      <div key={index} className="ghost-stage" aria-hidden>
        <div className="ghost-heading"><i /><i /></div>
        {index === 0 && <i className="ghost-source" />}
        <div className="podium-grid"><i /><i /><i /></div>
        <GhostRow />
        <i className="ghost-dots" />
      </div>) :
      <div aria-hidden>
        {variant === "profile" && <div className="ghost-profile">
          <i /><div><i /><i /><i /></div>
        </div>}
        {Array.from({ length: 6 }, (_, i) => <GhostRow key={i} />)}
      </div>}
  </div>
}

export function LoadError({ error, retry }: { error: Error; retry: () => void }) {
  return <div className="empty" role="alert">
    <strong>加载失败</strong>
    <small>{error.message}</small>
    <button className="action-quiet" onClick={retry}>重试</button>
    <a className="link" href="#/">返回热榜</a>
  </div>
}
