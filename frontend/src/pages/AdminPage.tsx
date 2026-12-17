import { useEffect, useState } from "react"
import { Activity, ArrowUpRight, Eye, LogOut, RefreshCw, Users, Waves } from "lucide-react"
import { activity, traffic, type Counts, type Row, type Traffic, type Visit } from "../api/admin"
import { excludeBrowser, isExcluded } from "../lib/traffic"
import { ApiError } from "../api/http"
import "../styles/admin.css"

const names: Record<string,string> = {
  home: "热榜首页", anime: "番剧榜", male: "男角色榜", female: "女角色榜",
  detail: "番剧详情", character: "角色详情", discover: "发现", sequel: "续作预测",
  mobile: "手机", tablet: "平板", desktop: "电脑", direct: "直接访问 / 未知"
}
const periods = { today: "今天", yesterday: "昨天", week: "近 7 天", month: "近 30 天", all: "全部", custom: "自定义" }
const metrics = { views: "有效浏览量", visitors: "访客数", sessions: "会话数" }
const icons = { views: Eye, visitors: Users, sessions: Waves }
const fmt = (n:number) => n.toLocaleString("zh-CN")
const day = () => new Date(Date.now()+28800000).toISOString().slice(0,10)
const quarter = (s:string) => s.slice(0,4)+" 年 "+Number(s.slice(5))+" 月"
const empty = <p className="no-data">这段时间还没有记录</p>

function Trend({rows, metric}: {rows: Row[]; metric: keyof Counts}) {
  const [focus, setFocus] = useState<number>()
  const max = Math.max(1,...rows.map(r=>r[metric]))
  const x = (i:number) => rows.length === 1 ? 400 : i*800/(rows.length-1)
  const y = (r:Row) => 134-126*r[metric]/max
  const line = rows.map((r,i)=>x(i)+","+y(r)).join(" ")
  const i = Math.min(focus ?? rows.length-1,rows.length-1)
  return <section className="panel trend">
    <header><h2>{metrics[metric]}趋势</h2><span>{rows[i].label}　<b>{fmt(rows[i][metric])}</b></span></header>
    <svg viewBox="0 0 800 144" preserveAspectRatio="none" role="img" aria-label={metrics[metric]+"趋势"}
      onPointerLeave={()=>setFocus(undefined)} onPointerMove={e=>{
        const box = e.currentTarget.getBoundingClientRect()
        setFocus(Math.max(0,Math.round((e.clientX-box.left)/box.width*(rows.length-1))))
      }}>
      <defs><linearGradient id="wash" x2="0" y2="1"><stop stopColor="#6ddbd1" stopOpacity=".32"/><stop offset="1" stopColor="#6ddbd1" stopOpacity="0"/></linearGradient></defs>
      {[8,50,92,134].map(v=><path key={v} d={"M0 "+v+"h800"} stroke="#ffffff18" strokeDasharray="4 5"/>)}
      <polygon points={"0,134 "+line+" 800,134"} fill="url(#wash)"/>
      <polyline points={line} fill="none" stroke="#73e3d3" strokeWidth="2.5" strokeLinejoin="round" vectorEffect="non-scaling-stroke"/>
      <path d={"M"+x(i)+" 0v134"} stroke="#96ffef99" vectorEffect="non-scaling-stroke"/>
    </svg>
    <div className="ticks">{rows.map((r,j)=> (j===0 || j===rows.length-1 || (j%Math.ceil(rows.length/6)===0 && rows.length-1-j>=Math.ceil(rows.length/6))) ?
      <span key={r.label}>{r.label.length === 5 ? r.label : r.label.slice(5).replace("-","/")}</span>:null)}</div>
  </section>
}

function Ranking({title,rows,sort}: {title:string;rows:Row[];sort:"views"|"visitors"}) {
  const [more,setMore] = useState(false)
  const list = [...rows].sort((a,b)=>b[sort]-a[sort])
  return <section className="panel ranks">
    <header><h2>{title}</h2><span>{rows.length} 项</span></header>
    {!rows.length ? empty : <>
      <div className="rankrow legend"><span>名称</span><span>浏览量</span><span>访客数</span></div>
      {list.slice(0,more?undefined:8).map((r,i)=><div className="rankrow" key={r.bgmId ?? r.label}>
        <div><i>{i+1}</i>{r.bgmId ? <a href={"#/anime/"+r.bgmId} title={r.label} target="_blank" rel="noopener">{r.label}</a>:quarter(r.label)}</div>
        <span className={sort==="views"?"accent":""}>{fmt(r.views)}</span>
        <span className={sort==="visitors"?"accent":""}>{fmt(r.visitors)}</span>
        <em style={{width:100*r[sort]/list[0][sort]+"%"}}/>
      </div>)}
      {rows.length>8 && <button onClick={()=>setMore(!more)}>{more?"收起":"展开全部"}</button>}
    </>}
  </section>
}

function Distribution({title,rows}: {title:string; rows:Row[]}) {
  const total = rows.reduce((n,r)=>n+r.views,0)
  return <section className="panel distribution"><header><h2>{title}</h2><span>浏览量</span></header>
    {rows.length ? rows.map(r=><div key={r.label}>
      <div><span>{names[r.label] ?? r.label}</span><b>{fmt(r.views)}</b><small>{Math.round(100*r.views/total)}%</small></div>
      <progress value={r.views} max={total}/>
    </div>):empty}
  </section>
}

function VisitorLog({group,token,start,end}:{
  group:Traffic["recent"][number]; token:string; start:string; end:string
}) {
  const [items,setItems] = useState<Visit[]>([])
  const [more,setMore] = useState(true)
  const [busy,setBusy] = useState(false)
  const [failed,setFailed] = useState(false)
  async function load(){
    if(busy || !more) return
    setBusy(true)
    setFailed(false)
    try {
      const result = await activity(token,group.id,start,end,items.at(-1)?.id)
      setItems(old=>old.concat(result.items))
      setMore(result.more)
    } catch { setFailed(true) }
    finally { setBusy(false) }
  }
  return <details onToggle={e=>{if(e.currentTarget.open && !items.length) void load()}}>
    <summary><time>{group.time}</time><span>{names[group.device]}访客</span>
      <small>{group.actions} 次操作 · {group.views} 次有效</small></summary>
    {items.map(r=><div key={r.id}><time>{r.time}</time>
      <span>{r.title || names[r.page]}{r.season && " · "+quarter(r.season)}</span>
      {!r.counted && <small>重复</small>}</div>)}
    {more && <button disabled={busy} onClick={load}>{busy?"正在读取…":failed?"读取失败，重试":"加载更多"}</button>}
  </details>
}

function BrowserExclusion(){
  const [excluded,setExcluded] = useState(isExcluded)
  const [failed,setFailed] = useState(false)
  useEffect(()=>{
    const sync = ()=>setExcluded(isExcluded())
    window.addEventListener("storage",sync)
    return ()=>window.removeEventListener("storage",sync)
  },[])
  return <div className="exclusion">
    <span>{failed?"无法保存，请允许网站存储":excluded?"此浏览器已排除":"此浏览器的访问会计入统计"}</span>
    <button onClick={()=>{
      try { excludeBrowser(!excluded); setExcluded(!excluded); setFailed(false) }
      catch { setFailed(true) }
    }}>{excluded?"恢复统计":"排除此浏览器"}</button>
  </div>
}

function Dashboard({data:d,token}:{data:Traffic;token:string}) {
  const [sort,setSort] = useState<"views"|"visitors">("views")
  const [metric,setMetric] = useState<keyof Counts>("views")
  return <>
    <div className="range">{d.start} 至 {d.end} · 北京时间</div>
    <div className="totals">
      {(Object.keys(metrics) as (keyof Counts)[]).map(k=>{
        const Icon = icons[k]
        return <button key={k} aria-pressed={metric===k} onClick={()=>setMetric(k)}>
          <span><Icon size={17}/>{metrics[k]}</span><strong>{fmt(d.total[k])}</strong>
        </button>
      })}
      <div><span><Activity size={17}/>在线估算</span><strong>{fmt(d.active)}</strong><small>近 5 分钟</small></div>
    </div>
    <Trend rows={d.trend} metric={metric}/>
    <header className="ranktools"><h2>热门内容</h2><div>
      <button aria-pressed={sort==="views"} onClick={()=>setSort("views")}>按浏览量</button>
      <button aria-pressed={sort==="visitors"} onClick={()=>setSort("visitors")}>按访客数</button>
    </div></header>
    <div className="columns">
      <Ranking title="季度排行" rows={d.seasons} sort={sort}/>
      <Ranking title="番剧详情排行" rows={d.anime} sort={sort}/>
    </div>
    <div className="columns breakdown">
      <Distribution title="访问来源" rows={d.sources}/>
      <Distribution title="设备分布" rows={d.devices}/>
      <Distribution title="页面分布" rows={d.pages}/>
    </div>
    <section className="panel recent"><header><h2>最近访问</h2><span>所选时段 · 最近 15 位访客</span></header>
      {d.recent.length?d.recent.map(group=><VisitorLog key={group.id+"-"+d.start+"-"+d.end}
        group={group} token={token} start={d.start} end={d.end}/>):empty}
    </section>
    <footer>页面在前台打开即记录。每位访客 30 分钟内浏览同一季度的各榜单、同一番剧或同一角色各计一次。重复操作可在最近访问中查看。</footer>
    <footer>访客按匿名浏览器标识去重，30 分钟无浏览后重新计会话。在线估算为近 5 分钟有浏览的访客，与日期筛选无关。来源按会话入口统计，季度排行包含首页与各榜单。{d.first ? "首条记录于 "+d.first+"。":"等待首次访问。"}每分钟刷新。</footer>
  </>
}

export default function AdminPage(){
  const [token,setToken] = useState("")
  useEffect(()=>{ sessionStorage.removeItem("aniheat.admin") },[])
  const [period,setPeriod] = useState("week")
  const [start,setStart] = useState(day)
  const [end,setEnd] = useState(day)
  const [data,setData] = useState<Traffic>()
  const [error,setError] = useState("")
  const [busy,setBusy] = useState(false)
  const [refresh,setRefresh] = useState(0)
  const invalid = period==="custom" && (!start || !end || start>end || end>day())
  useEffect(()=>{
    if(!token || invalid) return
    const controller = new AbortController()
    setBusy(true)
    setError("")
    traffic(token,period,start,end,controller.signal).then(d=>{
      if(!controller.signal.aborted) setData(d)
    }).catch(e=>{
      if(controller.signal.aborted) return
      if(e instanceof ApiError && [401,503].includes(e.status)){setToken("");setData(undefined)}
      setError(e.message)
    }).finally(()=>{if(!controller.signal.aborted)setBusy(false)})
    const t=setTimeout(()=>setRefresh(n=>n+1),60000)
    return ()=>{clearTimeout(t);controller.abort()}
  },[token,period,start,end,refresh,invalid])

  if(!token) return <main className="traffic login">
    <form className="panel" onSubmit={e=>{e.preventDefault();setToken(String(new FormData(e.currentTarget).get("password")))}}>
      <img src="/aniheat.svg" alt="AniHeat" width="165"/>
      <h1>站点访问统计</h1>
      <input required name="password" aria-label="站长口令" type="password" autoComplete="current-password" placeholder="站长口令"/>
      {error && <p role="alert">{error}</p>}
      <button type="submit">查看统计 <ArrowUpRight size={18}/></button>
      <a href="#/">返回热榜</a>
    </form>
  </main>
  return <main className="traffic">
    <header className="trafficbar">
      <a href="#/"><img width="142" src="/aniheat.svg" alt="AniHeat"/></a>
      <button title="刷新" aria-label="刷新" onClick={()=>setRefresh(n=>n+1)}><RefreshCw size={17} className={busy?"spinning":""}/></button>
      <button onClick={()=>{setData(undefined);setError("");setToken("")}}><LogOut size={16}/>退出</button>
    </header>
    <div className="filters"><h1>{data?.sample ? "示例数据" : "访问概览"}</h1>
      <select aria-label="统计时段" value={period} onChange={e=>{setData(undefined);setPeriod(e.target.value)}}>
        {Object.entries(periods).map(([v,label])=><option key={v} value={v}>{label}</option>)}
      </select>
    </div>
    {period==="custom" && <div className="dates"><input aria-label="开始日期" type="date" value={start} max={day()} onChange={e=>{setData(undefined);setStart(e.target.value)}}/>
      至<input aria-label="结束日期" type="date" value={end} max={day()} onChange={e=>{setData(undefined);setEnd(e.target.value)}}/></div>}
    {(invalid||error) && <p role="alert">{invalid?"请选择有效的日期范围":error}</p>}
    {data && <BrowserExclusion/>}
    {!invalid && data && <Dashboard data={data} token={token}/>}
    {busy && !data && <p>正在读取统计…</p>}
  </main>
}
