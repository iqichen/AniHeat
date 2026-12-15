import {useState} from "react"
import {useData,type Overview,type Quote,type Kind} from "../api/client"
import {animeLink} from "../lib/router"
import {colors,kinds,num,pct,seasonName,title} from "../lib/theme"
import {Cover,CoverRow,Icon} from "../components/Layout"
import {Feedback,Metrics,Rank,Prediction} from "../components/UI"

const groups=[["highHigh","高热度 · 高概率","#c895ff"],["lowHigh","低热度 · 高概率","#4cc9ff"],["highLow","高热度 · 低概率","#ff86b7"],["lowLow","低热度 · 低概率","#a5b4d6"]] as const
function Lines({first}:{first:Quote|null}) {
  const list=useData<Quote[]>("/quotes")
  const [index,next]=useState(0)
  const quotes=[...(first?[first]:[]),...(list.data||[]).filter(q=>q.id!==first?.id)]
  const q=quotes[index%quotes.length]
  if(!q) return list.data?null:<Feedback state={list}/>
  return <button className="panel quote w-full text-center" onClick={()=>next(i=>i+1)} aria-label="切换名台词">
    <span className="block whitespace-pre-line">{Array.isArray(q.lines)&&q.lines.length?q.lines.join("\n"):q.text}</span>
    <small>—— {q.char} 《{q.work}》　↻</small>
  </button>
}
export default function OverviewPage() {
  const state=useData<Overview>("/overview")
  const d=state.data
  if(!d)return <Feedback state={state}/>
  const s=d.stats
  return <>
    <section className="hero panel">
      <div className="relative z-10">
        <div className="eyebrow">ANIHEAT　/　{d.season}　数据总览</div>
        <h1 className="my-3">番剧<span className="ink">数研所</span></h1>
        <p>{seasonName(d.season)} 新番热度与续作预测　·　{d.asOf?.slice(0,10)} 更新</p>
        <button className="search mt-5" onClick={()=>window.dispatchEvent(new Event("search-anime"))}><Icon name="search"/>搜索番剧、角色或 IP</button>
      </div>
      <svg className="signal" aria-hidden viewBox="0 0 480 210" preserveAspectRatio="none">
        {Array.from({length:22},(_,i)=><path key={i} d={`M0 ${140+i*3} C110 ${210-i*5},130 ${-65+i*14},235 ${110+i*3} S360 ${-100+i*9},500 ${55+i*5}`} stroke={i<8?"#4cc9ff":i<16?"#b06cff":"#ff5f9e"} strokeWidth="1.3" fill="none" opacity={.35+i*.02}/>)}
      </svg>
    </section>
    <Metrics items={[[ "收录番剧",num(s.animeCount)],["收录角色",num(s.characterCount)],["覆盖季度",num(s.seasonCount)],["模型收录",num(s.modelCount)]]}/>
    <div className="heading"><h2>当季热度</h2><a href="#/heat">完整榜单 ↗</a></div>
    <div className="grid gap-3">
      {(Object.keys(kinds) as Kind[]).map(k=><section className="panel" key={k}>
        <a className="heading mb-2" style={{color:colors[k]}} href={"#/heat?season="+d.season+"&type="+k}><b>{kinds[k]}榜</b><span>TOP 05 ›</span></a>
        {d.heatTop[k].slice(0,5).map(r=>k==="anime"
          ? <CoverRow key={r.rank} url={r.coverUrl} compact><Rank row={r} compact kind={k}/></CoverRow>
          : <Rank key={r.rank} row={r} compact kind={k}/>)}
        {!d.heatTop[k].length&&<p>本季暂无排名</p>}
      </section>)}
    </div>
    <div className="heading"><h2>黄金官宣窗口</h2><a href="#/sequel?tab=windows">续作观测 ↗</a></div>
    <div className="cards">{d.goldenWindows.slice(0,3).map(r=><CoverRow key={r.bgmId} url={r.coverUrl}><Prediction row={r} windowed/></CoverRow>)}</div>
    {!d.goldenWindows.length&&<p>当前暂无黄金窗口</p>}
    <div className="heading"><h2>热度 × 续作概率</h2><small>未分类 {d.quadrants.unknown.length} 部</small></div>
    <div className="grid gap-3">{groups.map(([key,label,color])=>{
      const rows=d.quadrants[key]
      return <section className="panel" key={key} style={{backgroundImage:"linear-gradient(125deg,"+color+"16,transparent)"}}>
        <div className="heading mb-2" style={{color}}><b>{label}</b><b>{rows.length} 部</b></div>
        {rows.slice(0,3).map((r,i)=><a key={i} className="line" href={r.bgmId?animeLink(r.bgmId):undefined}><Cover url={r.coverUrl}/><span className="flex-1 truncate">{title(r)}</span><small>续作 {pct(r.pRemain??r.pTotal)}</small></a>)}
        {!rows.length&&<small>暂无样本</small>}
      </section>
    })}</div>
    <Lines first={d.quote}/>
  </>
}
