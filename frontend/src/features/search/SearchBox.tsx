import { useEffect, useRef, useState } from "react"
import { ArrowLeft, ChevronRight, Search, X } from "lucide-react"
import { maxSearchLimit, searchLimit, useSearch } from "../../api/anime"
import { useTrend } from "../../api/heat"
import type { Search as SearchData } from "../../api/types"
import { formatSeason, formatTitle } from "../../lib/format"
import { animeLink, navigate, useEntryState, useListPosition } from "../../lib/router"
import { useCharacter } from "../character/CharacterProvider"
import { Cover } from "../../ui/Cover"
import "./search.css"

type Choice = { name: string; target: { ipId: string } }
const groups = { anime: "番剧", characters: "角色", ips: "IP" }
type Group = keyof typeof groups
type SearchState = { text: string; tab: Group | null; choice: Choice | null; limit: number }
const initial: SearchState = { text: "", tab: null, choice: null, limit: searchLimit }

function ipChoice(ip: SearchData["ips"][number]) {
  return { name: formatTitle(ip), target: { ipId: ip.ipId } }
}

function Related({ choice, back }: { choice: Choice; back: () => void }) {
  const trend = useTrend(choice.target)
  const restore = useListPosition("relatedPosition", choice.target.ipId)
  const rows = trend.data?.rows.slice().reverse() ?? []
  const seen = new Set<number>()
  const works = rows.filter(row => {
    if (!row.bgmId || seen.has(row.bgmId)) return false
    seen.add(row.bgmId)
    return true
  })
  return <div className="search-results" ref={works.length ? restore : undefined}>
    <button className="search-return" onClick={back}><ArrowLeft size={16} />{choice.name} · 关联作品</button>
    {trend.isPending ? <p role="status">正在加载…</p> :
      trend.error ? <p role="alert">加载失败 <button className="link" onClick={() => trend.refetch()}>重试</button></p> :
      !works.length ? <p>暂无关联的上榜作品</p> :
      works.map(row => <a key={row.bgmId} className="search-hit" href={animeLink(row.bgmId!, row.season)}>
        <Cover url={row.coverUrl} />
        <div><strong>{row.animeRaw || row.titleRaw || row.nameCn || "未命名"}</strong>
          <small>{row.season && formatSeason(row.season)} · 第 {row.rank} 名</small></div>
        <ChevronRight size={16} />
      </a>)}
  </div>
}

function Matches({ data, search, update, loadingMore }: {
  data: SearchData; search: SearchState; update: (value: Partial<SearchState>) => void; loadingMore: boolean
}) {
  const openCharacter = useCharacter()
  const { choice, tab, limit } = search
  const keys = Object.keys(groups) as Group[]
  const active = tab && data[tab].length ? tab : keys.find(k => data[k].length)
  const restore = useListPosition("searchPosition:" + active, search.text.trim())
  if (!active) return <p role="status">未找到匹配结果，试试其他名称或 ID。</p>
  if (choice) return <Related choice={choice} back={() => update({ choice: null })} />
  return <div className="search-results" ref={restore} aria-busy={loadingMore}>
    <div className="search-groups" role="group" aria-label="搜索结果类型">
      {keys.map(k => <button key={k} aria-pressed={active === k} disabled={!data[k].length}
        onClick={() => update({ tab: k })}>{groups[k]} {data[k].length}{data[k].length >= limit && "+"}</button>)}
    </div>
    {active === "anime" && data.anime.map(a =>
      <a className="search-hit" key={a.animeId} href={a.bgmId ? animeLink(a.bgmId) : undefined}>
        <Cover url={a.coverUrl} />
        <div><strong>{formatTitle(a)}</strong>
          <small>{[a.heatSeason ? formatSeason(a.heatSeason) + "季榜" : a.season && formatSeason(a.season),
            a.bgmId ? "Bangumi ID " + a.bgmId : "暂无详情"].filter(Boolean).join(" · ")}</small>
        </div>
        {a.bgmId && <ChevronRight size={16} />}
      </a>)}
    {active === "characters" && data.characters.map(c =>
      <button className="search-hit" key={c.charId}
        aria-haspopup="dialog" onClick={() => openCharacter(c)}>
        <Cover url={c.coverUrl} />
        <div><strong>{formatTitle(c)}</strong><small>{c.nameJp && c.nameCn ? c.nameJp : "角色"} · ID {c.charId}</small></div>
        <ChevronRight size={16} />
      </button>)}
    {active === "ips" && data.ips.map(ip =>
      <button className="search-hit" key={ip.ipId}
        onClick={() => update({ choice: ipChoice(ip) })}>
        <div><strong>{formatTitle(ip)}</strong><small>IP · 关联作品</small></div>
        <ChevronRight size={16} />
      </button>)}
    {loadingMore ? <p role="status">正在加载…</p> : data[active].length >= limit && limit < maxSearchLimit &&
      <button className="search-return" onClick={() => update({ limit: Math.min(limit * 2, maxSearchLimit) })}>查看更多</button>}
  </div>
}

export default function SearchBox() {
  const [search, setSearch] = useEntryState("search", initial)
  const { text, choice, limit } = search
  const openCharacter = useCharacter()
  function update(value: Partial<SearchState>) {
    setSearch(prev => ({ ...prev, ...value }))
  }
  function setText(text: string) {
    setSubmitted(false)
    update({ text, choice: null, limit: searchLimit })
  }
  const [term, setTerm] = useState(text.trim())
  const [submitted, setSubmitted] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  const q = text.trim()
  useEffect(() => {
    const timer = window.setTimeout(() => setTerm(q), 240)
    return () => clearTimeout(timer)
  }, [q])
  const result = useSearch(term === q ? term : "", limit)
  useEffect(() => {
    if (!submitted || term !== q || result.isPending || result.isPlaceholderData) return
    setSubmitted(false)
    if (!q || choice || !result.isSuccess) return
    const { anime, characters, ips } = result.data
    const exact = anime.find(a => a.bgmId && String(a.bgmId) === q)
    if (exact?.bgmId) return navigate(animeLink(exact.bgmId))
    if (anime.length + characters.length + ips.length !== 1) return
    if (anime[0]?.bgmId) navigate(animeLink(anime[0].bgmId))
    else if (characters[0]) openCharacter(characters[0])
    else if (ips[0]) update({ choice: ipChoice(ips[0]) })
  }, [submitted, term, q, choice, result.isPending, result.isPlaceholderData, result.isSuccess, result.data, openCharacter])
  return <div className="global-search" role="search">
    <div className="searchbox">
      <Search size={18} />
      <input ref={input} autoFocus type="search" enterKeyHint="search"
        aria-label="搜索番剧、角色或 IP" placeholder="搜索番剧、角色或 IP" value={text}
        onChange={e => setText(e.target.value)}
        onKeyDown={e => {
          if (e.key !== "Enter" || e.nativeEvent.isComposing || !q || choice) return
          e.preventDefault()
          setTerm(q)
          setSubmitted(true)
        }} />
      {text && <button className="icon" aria-label="清空搜索" onClick={() => {
        setText("")
        input.current?.focus()
      }}><X /></button>}
    </div>
    {!q ? null :
      term !== q || result.isPending ? <p role="status">正在搜索…</p> :
      result.error ? <p role="alert">加载失败 <button className="link" onClick={() => result.refetch()}>重试</button></p> :
      <Matches data={result.data} search={search} update={update} loadingMore={result.isPlaceholderData} />}
  </div>
}
