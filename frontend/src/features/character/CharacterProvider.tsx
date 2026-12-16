import { createContext, lazy, Suspense, useContext, useEffect, useState, type ReactNode } from "react"
import type { RecordRow } from "../../api/types"

type Character = Pick<RecordRow, "charId" | "charRaw" | "nameCn" | "nameJp" | "animeRaw" |
  "gender" | "topVideos" | "coverUrl" | "bgmId">
export type Target = { charId: number; entry: Character; season?: string }
const CharacterSheet = lazy(() => import("./CharacterSheet"))
const Open = createContext<(entry: Character, season?: string) => void>(() => {})
export const useCharacter = () => useContext(Open)

export function CharacterProvider({ children }: { children: ReactNode }) {
  const [target, setTarget] = useState<Target | null>(null)
  useEffect(() => {
    const close = () => setTarget(null)
    window.addEventListener("hashchange", close)
    return () => window.removeEventListener("hashchange", close)
  }, [])
  return <Open.Provider value={(entry, season) => {
    if (entry.charId) setTarget({ charId: entry.charId, entry, season })
  }}>
    {children}
    {target && <Suspense fallback={null}>
      <CharacterSheet target={target} close={() => setTarget(null)} />
    </Suspense>}
  </Open.Provider>
}
