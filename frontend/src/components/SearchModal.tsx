import {useEffect,useRef,useState} from "react"
import {query,useData,useDebounce,type Search,type Predictions,type Board,type Seasons} from "../api/client"
import {animeLink} from "../lib/router"
import {title} from "../lib/theme"
import {Feedback,SeasonSelect} from "./UI"

type Selection={id:number;name:string;character?:Search["characters"][number]}
type Close={close:()=>void}
function Related({selection,close}:Close & {selection:Selection}) {
  const {id,name,character}=selection
  const [chosen,choose]=useState("")
  const seasons=useData<Seasons>("/heat/seasons")
  const season=chosen||seasons.data?.currentSeason||""
  const related=useData<Predictions>(name?query("/curve/list",{status:"all",sort:"pTotal",q:name,limit:80,offset:0}):"")
  const matches=related.data?.items.filter(a=>id!=null&&a.ipId===id)??[]
  const fallback=!name||!!related.error||!!related.data&&!matches.length
  const boardPath=(type:string)=>fallback&&season?query("/heat/board",{season,type}):""
  const primary=useData<Board>(boardPath(character?"female":"anime"))
  const male=useData<Board>(character?boardPath("male"):"")
  const rows=[...(primary.data?.rows??[]),...(male.data?.rows??[])].filter(r=>
    character?"charId" in r&&r.charId===character.bgmCharId:id!=null&&r.ipId===id)
  const list=fallback?rows.map(r=>({id:r.bgmId,name:"animeRaw" in r?r.animeRaw:r.titleRaw})):
    matches.map(r=>({id:r.bgmId,name:title(r)}))
  const single=list.length===1?list[0]?.id:undefined
  useEffect(()=>{
    if(single){location.hash=animeLink(single);close()}
  },[single,close])
  if(!fallback&&!related.data)return <Feedback state={related}/>
  return <>
    {fallback&&<div className="heading"><small>在季度榜单中匹配</small>
      {seasons.data?<SeasonSelect data={seasons.data} value={season} onChange={choose}/>:<Feedback state={seasons}/>}
    </div>}
    {list.map(a=><a key={a.id} className="line" href={animeLink(a.id)} onClick={close}>{a.name}<small>#{a.id} ›</small></a>)}
    {fallback&&season&&!list.length&&(!primary.data?<Feedback state={primary}/>:character&&!male.data?<Feedback state={male}/>:<p>本季未找到关联作品，可切换季度或搜索番剧名。</p>)}
  </>
}

export default function SearchModal({close}:Close) {
  const dialog=useRef<HTMLDialogElement>(null)
  const [text,set]=useState("")
  const [ip,pick]=useState<Selection|null>(null)
  const q=useDebounce(text)
  const result=useData<Search>(q?query("/search",{q,limit:12}):"")
  const data=result.data
  useEffect(()=>{dialog.current?.showModal()},[])
  return <dialog ref={dialog} aria-label="全局搜索" onCancel={close} onClick={e=>{if(e.target===dialog.current)close()}}>
    <div className="p-4 space-y-3">
      <div className="flex gap-2"><input type="search" autoFocus value={text} placeholder="输入番剧、IP 或角色名" onChange={e=>{set(e.target.value);pick(null)}} onKeyDown={e=>{
        if(!ip&&e.key==="Enter"&&!e.nativeEvent.isComposing&&data?.anime[0]&&text.trim()===q){location.hash=animeLink(data.anime[0].bgmId);close()}
      }}/><button className="chip" onClick={close}>关闭</button></div>
      {ip?<><button className="link" onClick={()=>pick(null)}>← 返回搜索 · {ip.character?title(ip.character):ip.name}</button>
        <Related selection={ip} close={close}/></>:
        !text.trim()?<p>按 Enter 打开首部作品</p>:text.trim()!==q || !data?<Feedback state={result}/>:<>
        {data.anime.map(a=><a className="line" key={a.bgmId} href={animeLink(a.bgmId)} onClick={close}><b>{title(a)}</b><small>{a.season}</small></a>)}
        {data.characters.map(c=>{
          const work=data.ips.find(i=>i.ipId===c.ipId)
          return <button className="line" key={c.bgmCharId} onClick={()=>pick({id:c.ipId,name:work?title(work):"",character:c})}>{title(c)}<small>角色 · {work?title(work):"关联作品"} ›</small></button>
        })}
        {data.ips.map(i=><button className="line" key={i.ipId} onClick={()=>pick({id:i.ipId,name:title(i)})}>{title(i)}<small>IP · 关联作品 ›</small></button>)}
        {!data.anime.length&&!data.ips.length&&!data.characters.length&&<p>没有匹配结果</p>}
      </>}
    </div>
  </dialog>
}