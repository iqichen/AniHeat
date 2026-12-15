import {useEffect,useState} from "react"
import {query,request,useData,type Catalog,type Jobs,type Seasons} from "../api/client"
import {Feedback,SeasonSelect} from "../components/UI"

const key="aniheat.admin"
function CatalogForm({catalog,submit,busy}:{catalog:Catalog;submit:(items:{title:string;compute:boolean;commonName:string}[])=>void;busy:boolean}) {
  const [ids,setIds]=useState(()=>new Set(catalog.rows.filter(r=>r.compute).map(r=>String(r.id))))
  return <>
    <div className="heading"><div className="flex items-center gap-3"><button className="link" onClick={()=>setIds(new Set(catalog.rows.map(r=>String(r.id))))}>全选</button>
      <button className="link" onClick={()=>setIds(new Set())}>清空</button></div>
      <button className="primary" disabled={!ids.size||busy} onClick={()=>submit(catalog.rows.map(r=>({title:String(r.id),compute:ids.has(String(r.id)),commonName:r.commonName||""})))}>提交跑榜 · {ids.size}</button></div>
    <div className="max-h-96 overflow-auto pr-2">{catalog.rows.map(r=>{const sid=String(r.id); return <label className="line cursor-pointer" key={sid}>
      <input type="checkbox" checked={ids.has(sid)} onChange={e=>{
        const next=new Set(ids)
        if(e.target.checked)next.add(sid)
        else next.delete(sid)
        setIds(next)
      }}/>
      <span className="flex-1">{r.title}<small className="block">{r.commonName?r.commonName+" · ":""}{r.kind} · {r.ratingCount} 人评分　{r.banLabel}</small></span>
      <small>#{r.bgmId}</small>
    </label>})}</div>
  </>
}
function Console({token,logout}:{token:string;logout:()=>void}) {
  const health=useData<Record<string,unknown>>("/admin/health",token)
  const jobs=useData<Jobs>("/admin/jobs",token,4000)
  const seasons=useData<Seasons>("/heat/seasons")
  const [choice,choose]=useState("")
  const season=choice||seasons.data?.currentSeason||""
  const catalog=useData<Catalog>(season?query("/admin/catalog",{season}):"",token)
  const [message,notify]=useState("")
  const [busy,setBusy]=useState(false)
  async function action(path:string,body?:unknown,method:"POST"|"DELETE"="POST") {
    setBusy(true);notify("正在执行…")
    try {
      const result=await request<{jobId?:string;duplicate?:boolean;position?:number}|null>("/admin/"+path,{token,method,body})
      notify(result?.jobId?(result.duplicate?"已在队列":"已提交")+" · "+result.jobId+" · 位置 "+(result.position??"—"):method==="DELETE"?"取消请求成功":"重建请求成功")
      jobs.retry()
      health.retry()
      if(path==="index/rebuild")catalog.retry()
    }catch(e){notify(e instanceof Error?e.message:"操作失败")}finally{setBusy(false)}
  }
  const j=jobs.data
  return <>
    <div className="heading"><h1>站长控制台</h1><button className="chip" onClick={logout}>退出登录</button></div>
    {message&&<p role="status" className="panel">{message}</p>}
    <div className="grid md:grid-cols-2 gap-4 items-start">
      <section className="panel space-y-4">
        <div className="heading flex-wrap"><h2>系统健康</h2><button disabled={busy} className="chip" onClick={()=>action("index/rebuild")}>重建索引与快照</button></div>
        {health.data?<pre>{JSON.stringify(health.data,null,2)}</pre>:<Feedback state={health}/>}
      </section>
      <section className="panel space-y-4">
        <div className="heading"><h2>任务队列</h2><small>每 4 秒更新</small></div>
        {j?<><p>{j.running?"运行中":"空闲"} · 等待 {j.queue.length} 项</p>
          {[j.current,...j.queue].map((job,i)=>{
            if(!job)return null
            const id=job.jobId??job.id
            return <div key={id??i} className="line"><div>{i===0?"执行中":"排队 "+i}　{job.season}　{job.status}
              <small className="block">{id}　{job.message} {job.progress}</small></div>
              {id!=null&&<button className="chip" disabled={busy} onClick={()=>action("jobs/"+encodeURIComponent(id),undefined,"DELETE")}>取消</button>}
            </div>
          })}
        </>:<Feedback state={jobs}/>}
      </section>
    </div>
    <section className="panel space-y-4">
      <div className="heading"><h2>季度目录</h2>{seasons.data?<SeasonSelect data={seasons.data} value={season} onChange={choose}/>:<Feedback state={seasons}/>}</div>
      {catalog.data?<CatalogForm key={season} catalog={catalog.data} busy={busy} submit={items=>action("jobs",{season,items})}/>:season&&<Feedback state={catalog}/>}
    </section>
  </>
}
export default function AdminPage() {
  const [token,set]=useState(()=>sessionStorage.getItem(key)||"")
  const [value,edit]=useState("")
  const session=useData<{admin:boolean}>(token?"/admin/session":"",token)
  useEffect(()=>{
    if(token && session.data?.admin) sessionStorage.setItem(key,token)
    else if(session.error==="口令无效或已过期") sessionStorage.removeItem(key)
  },[token,session.data,session.error])
  function logout(){sessionStorage.removeItem(key);set("");edit("")}
  if(token&&session.data?.admin)return <Console token={token} logout={logout}/>
  if(token&&!session.error&&!session.data)return <Feedback state={session}/>
  return <form className="panel max-w-md mx-auto space-y-4" onSubmit={e=>{
    e.preventDefault()
    if(!value.trim())return
    set(value.trim());edit("");session.retry()
  }}>
    <h1>站长登录</h1>
    <input required autoComplete="current-password" aria-label="站长口令" type="password" placeholder="Bearer Token" value={value} onChange={e=>edit(e.target.value)}/>
    {session.error&&<p role="alert">{session.error}</p>}
    <button className="primary w-full">登录控制台</button>
    {token&&<button type="button" className="link" onClick={logout}>清除会话</button>}
  </form>
}
