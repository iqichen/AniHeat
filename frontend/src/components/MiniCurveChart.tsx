import {useId,useRef,useState} from "react"
import {toBlob} from "html-to-image"
import {event,type Detail} from "../api/client"
import {pct,title} from "../lib/theme"
import {useImageSaver} from "./SaveSheet"

function Graph({anime,series:s,curve:c}:Detail) {
  const id=useId().replace(/[^a-z0-9]/gi,"")
  if(!s?.day.length)return <p className="py-6">暂无可绘制的概率序列</p>
  const start=s.start_date||anime.startDate||c?.startDate
  const days=(date?:string)=>Math.round((Date.parse(date?.slice(0,10)||"")-Date.parse(start?.slice(0,10)||""))/86400000)
  const end=s.end_day??days(anime.endDate||c?.endDate)
  const announced=c?.announced||s.announced||s.announce_day!=null
  const marker=announced?s.announce_day??days(c?.announceDate):days(new Date().toISOString())
  const marks=[
    {day:0,label:"开播",color:"#d6b3ff"},
    {day:end,label:"完结",color:"#ff91bc"},
    {day:marker,label:announced?"官宣":"今日",color:"#62daff"}
  ].filter(m=>Number.isFinite(m.day)&&m.day>=0)
  const max=Math.max(1,s.day[s.day.length-1]??0,...marks.map(m=>m.day))
  const x=(day:number)=>38+day/max*300
  const y=(p:number)=>172-118*Math.max(0,Math.min(1,p))
  const pts=s.day.flatMap((day,i)=>{
    const p=s.p[i]
    return p!=null&&Number.isFinite(p)?[[x(day),y(p)] as const]:[]
  })
  const first=pts[0],last=pts[pts.length-1]
  if(!first||!last)return <p>暂无有效概率</p>
  const line=pts.map(p=>p.join(",")).join(" ")
  return <svg role="img" aria-label="自开播日起的续作概率曲线" className="w-full mt-3" viewBox="0 0 352 200" fontSize="11">
    <defs>
      <linearGradient id={id+"line"}><stop stopColor="#ff5f9e"/><stop offset=".45" stopColor="#b06cff"/><stop offset="1" stopColor="#4cc9ff"/></linearGradient>
      <linearGradient id={id+"fill"} x2="0" y2="1"><stop stopColor="#ab78ff" stopOpacity=".4"/><stop offset="1" stopColor="#ab78ff" stopOpacity="0"/></linearGradient>
    </defs>
    {[0,.25,.5,.75,1].map(n=><g key={n}><text x="32" y={y(n)+4} textAnchor="end" fill="#b6c2df">{n*100}%</text><path d={"M38 "+y(n)+"h300"} stroke="#333c5e"/></g>)}
    <polygon points={first[0]+",172 "+line+" "+last[0]+",172"} fill={"url(#"+id+"fill)"}/>
    <polyline points={line} stroke={"url(#"+id+"line)"} strokeWidth="3" strokeLinejoin="round" fill="none"/>
    {marks.map((m,i)=><g key={m.label} fill={m.color}>
      <line x1={x(m.day)} x2={x(m.day)} y1={16+i*14} y2="172" stroke={m.color} strokeDasharray="3 4"/>
      <text x={x(m.day)} y={12+i*14} textAnchor={x(m.day)>240?"end":"start"}>{m.label} · {m.day} 天</text>
    </g>)}
    <circle cx={last[0]} cy={last[1]} r="3" fill="#72ddff"/>
    <text x="38" y="193" fill="#bcc9e6">{start?.slice(0,10)}</text><text x="338" y="193" textAnchor="end" fill="#bcc9e6">第 {max} 天</text>
  </svg>
}
export default function MiniCurveChart(props:Detail) {
  const {anime,curve:c}=props
  const ref=useRef<HTMLDivElement>(null)
  const [busy,set]=useState(false)
  const [error,fail]=useState(false)
  const saver=useImageSaver()
  async function download(){
    if(!ref.current)return
    set(true);fail(false)
    try{
      const blob=await toBlob(ref.current,{pixelRatio:3,backgroundColor:"#13182e",skipFonts:true})
      if(!blob)throw Error()
      saver.save(blob,"AniHeat-"+anime.bgmId+".png")
      event("curve_export")
    }catch{fail(true)}finally{set(false)}
  }
  return <>
    <section>
      <div ref={ref} className="panel report">
        <div className="eyebrow">ANIHEAT　/　KIZASHI　·　#{anime.bgmId}</div>
        <h2 className="mt-3">{title(anime)}</h2>
        <p className="mt-1">{c?.announced?"续作已官宣 "+(c.announceDate||""):c?.status==="completed"?"已完结":c?"续作概率预测":"暂无预测"}</p>
        <div className="grid grid-cols-2 gap-3 mt-5">
          {([["总概率",c?.pTotal],["剩余概率",c?.pRemain],["未来 30 天",c?.pNext30],["未来 90 天",c?.pNext90]] as const).map(([label,value])=>
            <div key={label} className="rounded-xl bg-black/20 px-3 py-2"><small>{label}</small><strong className="block text-xl text-sky-300">{pct(value)}</strong></div>)}
        </div>
        <Graph {...props}/>
        {c?.windowStart&&<p className="mt-4">黄金窗口　{c.windowStart} → {c.windowEnd}　{pct(c.windowProb)}</p>}
        <small className="block mt-4">番剧数研所　·　模型预测仅供参考</small>
      </div>
      <button className="primary w-full mt-3" disabled={busy} onClick={download}>{busy?"生成中…":"导出情报卡 PNG ↓"}</button>
      {error&&<p role="alert">图片生成失败，请重试</p>}
    </section>
    {saver.sheet}
  </>
}