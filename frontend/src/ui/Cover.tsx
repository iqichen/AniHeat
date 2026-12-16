import { useState } from "react"
import { AudioLines } from "lucide-react"

export function Cover({ url, large, priority }: {
  url?: string | null; large?: boolean; priority?: boolean
}) {
  const [failed, setFailed] = useState<string>()
  const src = typeof url === "string" ? url.trim() : ""
  return <span className={"cover" + (large ? " cover-large" : "")} aria-hidden="true">
    <AudioLines size={30} strokeWidth={1.3} />
    {src && failed !== src && <img src={src} alt="" referrerPolicy="no-referrer" draggable={false}
      decoding="async" loading={priority || large ? "eager" : "lazy"} fetchPriority={priority ? "high" : "auto"}
      onError={() => setFailed(src)} />}
  </span>
}
