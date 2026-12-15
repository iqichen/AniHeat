import {useState} from "react"
import {query,useData,useDebounce,type Predictions} from "../api/client"
import {CoverRow} from "../components/Layout"
import {Feedback,Prediction} from "../components/UI"
import {num} from "../lib/theme"

type Sort="pRemain"|"pTotal"|"pNext90"
export default function SequelPage({params}:{params:URLSearchParams}) {
  const windows=params.get("tab")!=="all"
  const [status,setStatus]=useState("pending")
  const [year,setYear]=useState("")
  const [sort,setSort]=useState<Sort>("pRemain")
  const [search,setSearch]=useState("")
  const q=useDebounce(search)
  const [page,setPage]=useState(0)
  const size=24
  const state=useData<Predictions>(windows?"/curve/windows?limit=40":query("/curve/list",{status,year,sort,q,limit:size,offset:page*size}))
  const d=state.data
  const m=d?.model
  const total=d?.total??0
  function turn(n:number){setPage(n);window.scrollTo(0,0)}
  return <>
    <section className="panel space-y-4">
      <div className="eyebrow">{(m?.name||"Kizashi").toUpperCase()}　/　{m?.version}　{d?.asOf?.slice(0,10)}</div>
      <h1>续作观测站</h1>
      {m&&<div className="flex flex-wrap gap-x-6 gap-y-2 text-sm text-slate-300">
        <span>AUC <b>{m.auc?.toFixed(3)??"—"}</b></span><span>两年 AUC <b>{m.auc2y?.toFixed(3)??"—"}</b></span>
        <span>日期误差 <b>{num(m.dateErrDays)} 天</b></span><span>特征 <b>{Array.isArray(m.features)?m.features.length:m.features}</b></span>
      </div>}
    </section>
    <div className="tabs"><a href="#/sequel?tab=windows" aria-current={windows?"page":undefined}>黄金官宣窗口</a><a href="#/sequel?tab=all" aria-current={!windows?"page":undefined}>全量预测榜</a></div>
    {!windows&&<div className="grid grid-cols-2 gap-2">
      <input className="col-span-2" type="search" placeholder="搜索预测榜" value={search} onChange={e=>{setSearch(e.target.value);setPage(0)}}/>
      <select aria-label="状态" value={status} onChange={e=>{setStatus(e.target.value);setPage(0)}}><option value="pending">待官宣</option><option value="announced">已官宣</option><option value="completed">已完结</option><option value="all">全部状态</option></select>
      <select aria-label="年份" value={year} onChange={e=>{setYear(e.target.value);setPage(0)}}><option value="">全部年份</option>{Array.from({length:new Date().getFullYear()-1959},(_,i)=>new Date().getFullYear()+1-i).map(y=><option key={y}>{y}</option>)}</select>
      <select className="col-span-2" aria-label="排序" value={sort} onChange={e=>{setSort(e.target.value as Sort);setPage(0)}}><option value="pRemain">剩余概率 ↓</option><option value="pTotal">总概率 ↓</option><option value="pNext90">90 天概率 ↓</option></select>
    </div>}
    {d?<><div className="cards">{d.items.map(r=><CoverRow key={r.bgmId} url={r.coverUrl}><Prediction row={r} windowed={windows} sort={sort}/></CoverRow>)}</div>
      {!d.items.length&&<p>暂无符合条件的作品</p>}
      {!windows&&<div className="heading"><button className="chip" disabled={!page} onClick={()=>turn(page-1)}>上一页</button><small>第 {page+1} 页 · 共 {total} 部</small><button className="chip" disabled={(page+1)*size>=total} onClick={()=>turn(page+1)}>下一页</button></div>}
    </>:<Feedback state={state}/>}
  </>
}
