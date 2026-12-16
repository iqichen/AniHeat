import { useEffect, useRef, useState } from "react"
import { ArrowLeft, ChevronRight, Search, X } from "lucide-react"
import { useSearch } from "../../api/anime"
import { useTrend, type TrendTarget } from "../../api/heat"
import type { Search as SearchData } from "../../api/types"
import { formatSeason, formatTitle } from "../../lib/format"
import { animeLink, useEntryState } from "../../lib/router"
import { useCharacter } from "../character/CharacterProvider"
import { Cover } from "../../ui/Cover"
import "./search.css"

type Choice = { name: string; target: TrendTarget }
const groups = { anime: "番剧", characters: "角色", ips: "IP" }
type Group = keyof typeof groups

function Related({ choice, back, close }: { choice: Choice; back: () => void; close?: () => void }) {
  const trend = useTrend(choice.target)
  const rows = trend.data?.rows.slice().reverse() ?? []
  const seen = new Set<number>()
  const works = rows.filter(row => {
    if (!row.bgmId || seen.has(row.bgmId)) return false
    seen.add(row.bgmId)
    return true
  })
  return <>
    <button className="search-return" onClick={back}><ArrowLeft size={16} />{choice.name} · 关联作品</button>
    {trend.isPending ? <p role="status">正在加载…</p> :
      trend.error ? <p role="alert">加载失败 <button className="link" onClick={() => trend.refetch()}>重试</button></p> :
      !works.length ? <p>暂无关联的上榜作品</p> :
      works.map(row => <a key={row.bgmId} className="search-hit" href={animeLink(row.bgmId!)} onClick={close}>
        <Cover url={row.coverUrl} />
        <div><strong>{row.animeRaw || row.titleRaw || row.nameCn || "未命名"}</strong>
          <small>{row.season && formatSeason(row.season)} · 第 {row.rank} 名</small></div>
        <ChevronRight size={16} />
      </a>)}
  </>
}

function Matches({ data, close }: { data: SearchData; close?: () => void }) {
  const openCharacter = useCharacter()
  const [choice, setChoice] = useEntryState<Choice | null>("ipChoice", null)
  const [tab, setTab] = useEntryState<Group | null>("searchTab", null)
  const keys = Object.keys(groups) as Group[]
  const active = tab && data[tab].length ? tab : keys.find(k => data[k].length)
  if (!active) return <p role="status">未找到匹配结果，试试其他名称或 ID。</p>
  if (choice) return <Related choice={choice} back={() => setChoice(null)} close={close} />
  return <>
    <div className="search-groups" role="group" aria-label="搜索结果类型">
      {keys.map(k => <button key={k} aria-pressed={active === k} disabled={!data[k].length}
        onClick={() => setTab(k)}>{groups[k]} {data[k].length}</button>)}
    </div>
    {active === "anime" && data.anime.map(a =>
      <a className="search-hit" key={a.animeId} href={a.bgmId ? animeLink(a.bgmId) : undefined}
        onClick={a.bgmId ? close : undefined}>
        <Cover url={a.coverUrl} />
        <div><strong>{formatTitle(a)}</strong>
          <small>{[a.season && formatSeason(a.season), a.bgmId ? "#" + a.bgmId : "暂无详情"].filter(Boolean).join(" · ")}</small>
        </div>
        {a.bgmId && <ChevronRight size={16} />}
      </a>)}
    {active === "characters" && data.characters.map(c =>
      <button className="search-hit" key={c.charId}
        aria-haspopup="dialog" onClick={() => { close?.(); openCharacter(c) }}>
        <Cover url={c.coverUrl} />
        <div><strong>{formatTitle(c)}</strong><small>{c.nameJp && c.nameCn ? c.nameJp : "角色"} · #{c.charId}</small></div>
        <ChevronRight size={16} />
      </button>)}
    {active === "ips" && data.ips.map(ip =>
      <button className="search-hit" key={ip.ipId}
        onClick={() => setChoice({ name: formatTitle(ip), target: { ipId: ip.ipId } })}>
        <div><strong>{formatTitle(ip)}</strong><small>IP · 关联作品</small></div>
        <ChevronRight size={16} />
      </button>)}
  </>
}

export default function SearchBox({ close }: { close?: () => void }) {
  const [local, setLocal] = useState("")
  const [saved, setSaved] = useEntryState("search", "")
  const [, setChoice] = useEntryState<Choice | null>("ipChoice", null)
  const text = close ? local : saved
  function setText(value: string) {
    setChoice(null)
    if (close) setLocal(value)
    else setSaved(value)
  }
  const [term, setTerm] = useState(text.trim())
  const input = useRef<HTMLInputElement>(null)
  const container = useRef<HTMLDivElement>(null)
  const q = text.trim()
  useEffect(() => {
    const timer = window.setTimeout(() => setTerm(q), 240)
    return () => clearTimeout(timer)
  }, [q])
  const result = useSearch(term === q ? term : "")
  return <div ref={container} className="global-search" role="search">
    <div className="searchbox">
      <Search size={18} />
      <input ref={input} autoFocus={!!close} type="search" enterKeyHint="search"
        aria-label="搜索番剧、角色或 IP" placeholder="搜索番剧、角色或 IP" value={text}
        onChange={e => setText(e.target.value)}
        onKeyDown={e => {
          if (e.key === "Enter" && !e.nativeEvent.isComposing && term === q) {
            container.current?.querySelector<HTMLElement>("a.search-hit[href],button.search-hit")?.click()
          }
        }} />
      {text && <button className="icon" aria-label="清空搜索" onClick={() => {
        setText("")
        input.current?.focus()
      }}><X /></button>}
    </div>
    {!q ? null :
      term !== q || result.isPending ? <p role="status">正在搜索…</p> :
      result.error ? <p role="alert">加载失败 <button className="link" onClick={() => result.refetch()}>重试</button></p> :
      <Matches key={term} data={result.data} close={close} />}
  </div>
}
