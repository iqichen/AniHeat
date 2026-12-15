import type {BoardRow,CharRow,CurveRow,Kind,Seasons} from "../api/client"
import {animeLink} from "../lib/router"
import {colors,kinds,num,pct,seasonName,title} from "../lib/theme"

export function Feedback({state}:{state:{error?:string;retry:()=>void}}) {
  return <div role="status" className="py-6 text-center text-slate-300">{state.error?<>{state.error} <button className="chip" onClick={state.retry}>重试</button></>:<span className="animate-pulse">正在读取数据…</span>}</div>
}
export function Metrics({items}:{items:[string,string][]}) {
  return <div className="grid grid-cols-2 md:grid-cols-4 gap-3">{items.map(([label,value])=><div className="panel metric" key={label}><small>{label}</small><strong className="block text-2xl mt-1">{value}</strong></div>)}</div>
}
export function SeasonSelect({data,value,onChange}:{data:Seasons;value:string;onChange:(s:string)=>void}) {
  const seasons=Array.from(new Set([value,...data.seasons.map(s=>s.season),...(data.openSeasons||[])].filter(Boolean))).sort().reverse()
  return <select aria-label="季度" value={value} onChange={e=>onChange(e.target.value)}>
    {Array.from(new Set(seasons.map(s=>s.slice(0,4)))).map(y=><optgroup key={y} label={y+" 年"}>
      {seasons.filter(s=>s.startsWith(y)).map(s=><option value={s} key={s}>{seasonName(s)}</option>)}
    </optgroup>)}
  </select>
}
export function Rank({row:r,kind,compact=false}:{row:BoardRow|CharRow;kind:Kind;compact?:boolean}) {
  const color=colors[kind]
  const anime="titleRaw" in r
  const level=Math.min(100,Math.max(0,(r.seasonPct??0)*(Number(r.seasonPct)>1?1:100)))
  return <a href={animeLink(r.bgmId)} className={"flex gap-3 items-center "+(compact?"line":"panel hoverable")}>
    <b className="font-mono text-lg" style={{color:r.rank<=3?color:"#98a4c8"}}>{String(r.rank).padStart(2,"0")}</b>
    <div className="flex-1 min-w-0">
      <b className={compact?"block truncate":"block"}>{anime?r.titleRaw:r.charRaw}</b>
      {!anime&&<small className="block truncate">{r.animeRaw}</small>}
      {!compact&&<>
        <div className="track my-2"><div style={{width:level+"%",background:color}}/></div>
        <small>季度水位 {r.seasonPct==null?"—":level.toFixed(1)+"%"} {anime&&r.banLabel}</small>
      </>}
    </div>
    <div className="text-right"><strong style={{color}}>{num(r.score)}</strong>
      {!compact&&<small className="block mt-1">{anime?(r.announced?"已官宣":"续作 "+pct(r.pRemain)):kinds[kind]}</small>}
    </div>
  </a>
}
export function Prediction({row:r,windowed=false,sort="pRemain"}:{row:CurveRow;windowed?:boolean;sort?:"pRemain"|"pTotal"|"pNext90"}) {
  const n=windowed?r.windowProb:r[sort]
  const label=windowed?"窗口概率":{pRemain:"剩余概率",pTotal:"总概率",pNext90:"90 天内"}[sort]
  return <a className="panel hoverable flex flex-col gap-3" href={animeLink(r.bgmId)}>
    <div className="flex justify-between gap-3"><div><b>{title(r)}</b><small className="block mt-1">{[r.studio,r.startDate].filter(Boolean).join(" · ")}</small></div>
      <div className="text-right shrink-0"><strong className="text-xl text-sky-300">{pct(n)}</strong><small className="block">{label}</small></div>
    </div>
    <div className="track mt-auto"><div style={{width:Math.max(0,Math.min(100,(n??0)*100))+"%"}}/></div>
    <small>{r.announced?"已官宣 · "+(r.announceDate||"日期未知"):windowed?[r.windowStart,r.windowEnd].join(" → "):"30 天内 "+pct(r.pNext30)+"　90 天内 "+pct(r.pNext90)}</small>
  </a>
}