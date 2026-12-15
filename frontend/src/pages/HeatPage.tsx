import {useState} from "react"
import {event,query,useData,type Board,type Kind,type Seasons} from "../api/client"
import {CoverRow} from "../components/Layout"
import {Feedback,Rank,SeasonSelect} from "../components/UI"
import {useImageSaver} from "../components/SaveSheet"
import PosterViewer from "../heat/PosterViewer"
import {colors,kinds} from "../lib/theme"

export default function HeatPage({params}:{params:URLSearchParams}) {
  const seasons=useData<Seasons>("/heat/seasons")
  const season=params.get("season")||seasons.data?.currentSeason||""
  const type=params.get("type")
  const kind:Kind=type==="male"||type==="female"?type:"anime"
  const link=(s:string,k:Kind)=>query("#/heat",{season:s,type:k})
  const board=useData<Board>(season?query("/heat/board",{season,type:kind}):"")
  const [filter,set]=useState("")
  const [poster,show]=useState(false)
  const [saving,busy]=useState(false)
  const [error,fail]=useState("")
  const saver=useImageSaver()
  const src=query("/api/poster",{season})
  async function download(){
    busy(true);fail("")
    try{
      const res=await fetch(src)
      if(!res.ok)throw Error()
      const blob=await res.blob()
      if(!blob.type.startsWith("image/"))throw Error()
      saver.save(blob,"AniHeat-"+season+".png")
      event("save")
    }catch{fail("海报下载失败，请重试")}finally{busy(false)}
  }
  const rows=board.data?.rows.filter(r=>("titleRaw" in r?r.titleRaw:r.charRaw+" "+r.animeRaw).toLowerCase().includes(filter.trim().toLowerCase()))
  return <>
    <div className="heading"><h1>热度榜</h1>{seasons.data&&<SeasonSelect data={seasons.data} value={season} onChange={s=>{set("");location.hash=link(s,kind)}}/>}</div>
    {!seasons.data&&<Feedback state={seasons}/>}
    <div className="panel space-y-4">
      <div className="flex flex-col gap-3">
        <div className="tabs">{(Object.keys(kinds) as Kind[]).map(k=><a key={k} onClick={()=>set("")} href={link(season,k)} aria-current={kind===k?"page":undefined} style={{color:colors[k]}}>{kinds[k]}</a>)}</div>
        <input type="search" placeholder="筛选榜内番剧或角色" value={filter} onChange={e=>set(e.target.value)}/>
      </div>
      {board.data&&<div className="heading flex-wrap">
        <small>共 {rows?.length} 条　·　{board.data.capturedAt?.slice(0,10)} 采集</small>
        {board.data.hasPoster&&<div className="flex gap-2"><button className="chip" onClick={()=>show(true)}>查看海报</button><button className="primary" disabled={saving} onClick={download}>{saving?"下载中…":"下载高清图 ↓"}</button></div>}
      </div>}
      {error&&<p role="alert">{error}</p>}
    </div>
    {rows?<div className="grid gap-3">{rows.map(r=>kind==="anime"
      ? <CoverRow key={r.rank} url={r.coverUrl}><Rank row={r} kind={kind}/></CoverRow>
      : <Rank row={r} key={r.rank} kind={kind}/>)}{!rows.length&&<p>暂无匹配的榜单记录</p>}</div>:season&&<Feedback state={board}/>}
    {poster&&<PosterViewer src={src} onClose={()=>show(false)}/>}
    {saver.sheet}
  </>
}
