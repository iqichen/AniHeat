import { useEffect, useMemo, useRef, useState } from "react"
import { useEntryState } from "../lib/router"
import { ChevronRight } from "lucide-react"
import type { Kind, Period } from "../api/types"
import type { useStage } from "../api/stage"
import { query } from "../api/http"
import { Skeleton, LoadError } from "../ui/Skeleton"
import { useAura } from "../features/stage/AuraBackdrop"
import { PodiumStage, type StageRow } from "../features/stage/PodiumStage"
import { FocusCarousel } from "../features/ranking/FocusCarousel"

type Props = { stage: ReturnType<typeof useStage> }

type BoardSectionProps = {
  title: string
  unit: string
  kind: Kind
  season: string
  period: Period
  rows: StageRow[]
  totalCount: number
  sourceNote?: string
  capturedAt?: string
  primary?: boolean
  activeIdx: number
  onActiveChange: (index: number) => void
  sectionRef: (el: HTMLElement | null) => void
}

function BoardSection({
  title, unit, kind, season, period, rows, totalCount, sourceNote, capturedAt, primary = false, activeIdx, onActiveChange, sectionRef
}: BoardSectionProps) {
  if (!rows.length) return null
  const top3 = rows.slice(0, 3)
  const safeIdx = Math.min(activeIdx, rows.length - 1)
  const activeRow = rows[safeIdx]
  const fullBoardHref = query("#/board", period === "weekly" ? { period, type: kind } : { season, type: kind })
  const Heading = primary ? "h1" : "h2"

  return <section ref={sectionRef} className={"stage-board" + (primary ? " stage-board-primary" : "")}>
    <header className="podium-header">
      <div className="podium-heading">
        <Heading>{title}</Heading>
        <span className="podium-badge">TOP {rows.length}</span>
        <a className="podium-all" href={fullBoardHref}>
          全部 {totalCount} {unit}<ChevronRight size={14} />
        </a>
      </div>
      {sourceNote && capturedAt && <p className="podium-source">
        <span>{sourceNote}</span>
        <time dateTime={capturedAt} title={capturedAt.slice(0, 10) + " 更新"}>
          {period === "weekly" ? "每日 04:00 更新" : capturedAt.slice(0, 10) + " 更新"}
        </time>
      </p>}
    </header>

    <PodiumStage
      rows={top3}
      season={season}
      period={period}
      label={`${title}前三`}
      priority={primary}
      activeRank={activeRow?.rank ?? null}
      onSelectRank={rank => {
        const idx = rows.findIndex(r => r.rank === rank)
        if (idx >= 0) onActiveChange(idx)
      }}
    />

    <FocusCarousel
      rows={rows}
      season={season}
      period={period}
      topScore={rows[0]?.score ?? 0}
      label={`${title}前 ${rows.length} 名`}
      active={safeIdx}
      onActiveChange={onActiveChange}
    />
  </section>
}

export default function StagePage({ stage }: Props) {
  const data = stage.data
  const { animeRows, femaleRows, maleRows } = useMemo(() => {
    const top = data?.top15
    return {
      animeRows: Array.isArray(top?.anime) ? top.anime.slice(0, 10) : [],
      femaleRows: Array.isArray(top?.female) ? top.female.slice(0, 10) : [],
      maleRows: Array.isArray(top?.male) ? top.male.slice(0, 10) : []
    }
  }, [data?.top15])
  const [animeIdx, setAnimeIdx] = useEntryState("animeIdx:" + data?.boardId, 0)
  const [femaleIdx, setFemaleIdx] = useEntryState("femaleIdx:" + data?.boardId, 0)
  const [maleIdx, setMaleIdx] = useEntryState("maleIdx:" + data?.boardId, 0)
  const [focusedKind, setFocusedKind] = useState<Kind>("anime")
  const sectionRefs = useRef<Record<Kind, HTMLElement | null>>({ anime: null, female: null, male: null })

  useEffect(() => {
    let raf = 0
    const syncFocus = () => {
      raf = 0
      const pivot = window.innerHeight * 0.42
      let best: Kind | null = null
      let bestDist = Infinity
      for (const k of ["anime", "female", "male"] as const) {
        const el = sectionRefs.current[k]
        if (!el) continue
        const rect = el.getBoundingClientRect()
        const center = rect.top + rect.height * 0.45
        const dist = Math.abs(center - pivot)
        if (dist < bestDist) {
          bestDist = dist
          best = k
        }
      }
      if (best) setFocusedKind(prev => prev === best ? prev : best)
    }
    const onScroll = () => {
      if (!raf) raf = window.requestAnimationFrame(syncFocus)
    }
    syncFocus()
    window.addEventListener("scroll", onScroll, { passive: true })
    window.addEventListener("resize", onScroll, { passive: true })
    return () => {
      if (raf) window.cancelAnimationFrame(raf)
      window.removeEventListener("scroll", onScroll)
      window.removeEventListener("resize", onScroll)
    }
  }, [data?.boardId])

  const activeCover = (
    focusedKind === "female" ? femaleRows[Math.min(femaleIdx, Math.max(0, femaleRows.length - 1))]?.coverUrl :
    focusedKind === "male" ? maleRows[Math.min(maleIdx, Math.max(0, maleRows.length - 1))]?.coverUrl :
    animeRows[Math.min(animeIdx, Math.max(0, animeRows.length - 1))]?.coverUrl
  ) ?? animeRows[0]?.coverUrl ?? femaleRows[0]?.coverUrl ?? maleRows[0]?.coverUrl ?? null

  useAura(activeCover)
  const hasAny = animeRows.length > 0 || femaleRows.length > 0 || maleRows.length > 0

  return <>
    {!data ? stage.error ? <LoadError error={stage.error} retry={stage.refetch} /> : <Skeleton variant="stage" /> :
      !hasAny ? <p className="empty">{data.period === "weekly" ? "近 7 天暂无热榜数据" : "本季暂无热榜数据"}</p> :
      <div key={data.boardId} className="stage-stack">
        <BoardSection
          title="番剧热度榜"
          unit="部"
          kind="anime"
          season={data.season}
          period={data.period}
          rows={animeRows}
          totalCount={data.counts.anime}
          sourceNote={data.sourceNote}
          capturedAt={data.capturedAt}
          primary
          activeIdx={animeIdx}
          onActiveChange={idx => { setAnimeIdx(idx); setFocusedKind("anime") }}
          sectionRef={el => { sectionRefs.current.anime = el }}
        />
        <BoardSection
          title="女角色热度榜"
          unit="位"
          kind="female"
          season={data.season}
          period={data.period}
          rows={femaleRows}
          totalCount={data.counts.female}
          activeIdx={femaleIdx}
          onActiveChange={idx => { setFemaleIdx(idx); setFocusedKind("female") }}
          sectionRef={el => { sectionRefs.current.female = el }}
        />
        <BoardSection
          title="男角色热度榜"
          unit="位"
          kind="male"
          season={data.season}
          period={data.period}
          rows={maleRows}
          totalCount={data.counts.male}
          activeIdx={maleIdx}
          onActiveChange={idx => { setMaleIdx(idx); setFocusedKind("male") }}
          sectionRef={el => { sectionRefs.current.male = el }}
        />
      </div>}
  </>
}
