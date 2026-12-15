import {useEffect} from "react"
import {event,useData,type Detail,type RecordRow} from "../api/client"
import {animeLink} from "../lib/router"
import {num,pct,title} from "../lib/theme"
import {Cover} from "../components/Layout"
import {Feedback,Metrics} from "../components/UI"
import MiniCurveChart from "../components/MiniCurveChart"

function History({heading,rows,characters}:{heading:string;rows:RecordRow[];characters?:Detail["characters"]}) {
  return <section className="panel">
    <h2 className="mb-3">{heading}</h2>
    {!rows.length&&<p>暂无记录</p>}
    {rows.map((r,i)=>{
      const char=characters?.find(c=>c.charId===r.charId)
      const name=characters?r.charRaw||r.charName||(char?title(char):title(r)):title(r)
      const rank = r.rank ?? (r as Record<string, unknown>).bestRank as number | undefined
      const score = r.score ?? (r as Record<string, unknown>).bestScore as number | undefined
      return <a className="line" key={i} href={r.bgmId?animeLink(r.bgmId):undefined}>
        <b className="text-purple-300">{rank?"#"+rank:"—"}</b>
        <div className="flex-1">{name==="未命名"?r.season||"—":name}
          {name!=="未命名"&&<small className="block">{r.season}</small>}</div>
        <div className="text-right">{num(score)}<small className="block">{r.pRemain!=null?"续作 "+pct(r.pRemain):"热度"}</small></div>
      </a>
    })}
  </section>
}
export default function AnimePage({id}:{id:string}) {
  const state=useData<Detail>("/anime/"+id+"?include=series")
  useEffect(()=>{event("curve_open")},[id])
  const d=state.data
  if(!d)return <Feedback state={state}/>
  const {anime:a,ip,sourceWork:work,producers}=d
  const sourceType=work?.sourceType||a.sourceType
  const progress=[
    work?.volumes!=null&&`${work.volumes} 卷`,
    work?.chapters!=null&&`${work.chapters} 话`,
    work?.adaptedVolume!=null&&work.adaptedVolume!==""&&`已改编至第 ${work.adaptedVolume} 卷`
  ].filter(Boolean).join(" · ")
  const hasWork=work&&(work.title||work.sourceType||work.status||progress)
  return <>
    <section className="panel profile-banner space-y-3">
      <a className="eyebrow" href={"#/heat?type=anime&season="+(a.season||"")}>← {a.season}　/　番剧档案　#{id}</a>
      <div className="flex items-center gap-4">
        <Cover url={a.coverUrl} large/>
        <div className="flex-1 space-y-2">
          <h1>{title(a)}</h1>
          {a.nameJp&&a.nameJp!==title(a)&&<small className="block">{a.nameJp}</small>}
          {a.studio&&<div className="text-sm font-semibold text-sky-200">{a.studio}</div>}
          <div className="flex flex-wrap gap-1.5">
            {sourceType&&<span className="badge">{sourceType}</span>}
            {work?.status&&<span className="badge text-pink-200">原作 · {work.status}</span>}
          </div>
        </div>
      </div>
      <p>{[a.type,a.episodes?a.episodes+" 话":"",a.startDate&&a.startDate+" 至 "+(a.endDate||"未定")].filter(Boolean).join(" · ")}</p>
      {!!a.tags?.length&&<div className="flex flex-wrap gap-2">{a.tags.map(t=><span className="badge" key={t}>{t}</span>)}</div>}
    </section>
    <Metrics items={[["Bangumi 评分",num(a.bgmScore)],["MAL 评分",num(a.malScore)],["Pixiv 插画",num(ip?.pixivIllusts??a.pixivIllusts)],["B 站热度",(()=>{const v=ip?.biliHeat??a.biliHeat;return v==null?"—":v>=1e8?(v/1e8).toFixed(2)+" 亿":v>=1e4?Math.round(v/1e4).toLocaleString()+" 万":num(v)})()]]}/>
    {(!!producers?.length||hasWork)&&<section className="panel credits">
      {!!producers?.length&&<div>
        <h2>制作委员会 / 出品方</h2>
        <ul className="flex flex-wrap gap-2">
          {producers.map(({name,role},i)=><li key={i} className="rounded-lg bg-white/5 px-2 py-1 text-sm">
            {name}{role&&role!=="producer"&&<small className="ml-1.5">{role}</small>}
          </li>)}
        </ul>
      </div>}
      {work&&hasWork&&<div>
        <h2>原作信息</h2>
        {work.title&&<strong>{work.title}</strong>}
        <p>{[sourceType,work.status,progress].filter(Boolean).join(" · ")}</p>
      </div>}
    </section>}
    <div className="grid gap-4 items-start">
      <MiniCurveChart {...d}/>
      <div className="space-y-4">
        <History heading="历季热度" rows={d.heatHistory}/>
        <History heading={"同 IP 战绩 · "+(ip?.nameCn||title(a))} rows={d.ipHistory}/>
        <History heading="上榜角色" rows={d.characterRanks} characters={d.characters}/>
        <History heading="同季对手" rows={d.peers}/>
      </div>
    </div>
  </>
}
