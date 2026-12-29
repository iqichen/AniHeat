import { createContext, useCallback, lazy, Suspense, useContext, useEffect, useState, type ReactNode } from "react"
import type { Period, RecordRow } from "../../api/types"

type Character = Pick<RecordRow, "charId" | "charRaw" | "nameCn" | "nameJp" | "animeRaw" |
  "gender" | "rank" | "topVideos" | "coverUrl" | "bgmId">
export type Target = { charId: number; entry: Character; season?: string; period: Period }
const CharacterSheet = lazy(() => import("./CharacterSheet"))
const Open = createContext<(entry: Character, season?: string, period?: Period) => void>(() => {})
export const useCharacter = () => useContext(Open)
const ActiveCharacter = createContext<number | undefined>(undefined)
export const useActiveCharacter = () => useContext(ActiveCharacter)

export function CharacterProvider({ children }: { children: ReactNode }) {
  const [target, setTarget] = useState<Target | null>(null)
  useEffect(() => {
    const close = () => setTarget(null)
    window.addEventListener("hashchange", close)
    return () => window.removeEventListener("hashchange", close)
  }, [])
  const open = useCallback((entry: Character, season?: string, period: Period = "seasonal") => {
    if (entry.charId && Number.isSafeInteger(entry.charId) && entry.charId > 0)
      setTarget({ charId: entry.charId, entry, season, period })
  }, [])
  return <Open.Provider value={open}>
    <ActiveCharacter.Provider value={target?.charId}>{children}</ActiveCharacter.Provider>
    {target && <Suspense fallback={<span className="audio-note" role="status">正在加载…</span>}>
      <CharacterSheet target={target} close={() => setTarget(null)} />
    </Suspense>}
  </Open.Provider>
}
