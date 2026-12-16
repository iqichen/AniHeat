import type { Kind } from "../api/types"
const kinds: Record<Kind, string> = { anime: "番剧", male: "男角色", female: "女角色" }

const options: Kind[] = ["anime", "male", "female"]

export function Segmented({ value, onChange }: { value: Kind; onChange: (kind: Kind) => void }) {
  return <div role="group" aria-label="榜单类型" className="segments">
    <i style={{ transform: "translateX(" + options.indexOf(value) * 100 + "%)" }} />
    {options.map(kind => <button key={kind} aria-pressed={kind === value}
      onClick={() => onChange(kind)}>{kinds[kind]}</button>)}
  </div>
}
