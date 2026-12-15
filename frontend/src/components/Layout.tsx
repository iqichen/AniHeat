import { useEffect,useState,type ReactNode } from "react"
import { useBgm } from "./BgmChip"
import SearchModal from "./SearchModal"

const paths={
  home:"M3 3h7v7H3z M14 3h7v10h-7z M3 14h7v7H3z M14 17h7v4h-7z",
  heat:"M4 20v-8h4v8z M10 20V4h4v16z M16 20V9h4v11z",
  sequel:"M2 17l6-7 5 4 8-10 M15 4h6v6 M3 21h18",
  search:"M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0 M16 16l5 5",
  admin:"M10 2h4l.7 2.8 2 .9 2.6-1.2 2 3.5-2.1 2 .1 3 2.1 2-2 3.5-2.8-1-2 1-.6 3.5h-4l-.7-3.4-2-.9-2.6 1.1-2-3.5 2.1-2v-3L2.6 8l2-3.5 2.7 1.2 2-.9z M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  music:"M4 10v4m4-9v14m4-16v18m4-14v10m4-8v6",
  next:"M5 5l11 7-11 7z M19 5v14",
  play:"M6 4l13 8-13 8z",pause:"M8 5v14m8-14v14"
}
export function Icon({name}:{name:keyof typeof paths}) {
  return <svg aria-hidden width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]}/></svg>
}
type CoverProps={url?:string|null; large?:boolean}
export function Cover({url,large=false}:CoverProps) {
  const [failed,setFailed]=useState<string>()
  const src=url?.trim()
  return <span aria-hidden="true" className={"cover "+(large?"cover-large":"w-10 h-14 rounded-lg")}>
    <svg viewBox="0 0 36 36" width="54%" fill="none" stroke="currentColor" strokeWidth="4" strokeLinecap="round" strokeLinejoin="round">
      <path d="M3 25L14 6l12 21M14 26l6-11m5-8 8 14"/>
    </svg>
    {src&&src!==failed&&<img key={src} className="absolute inset-0 size-full object-cover" src={src} alt=""
      loading={large?"eager":"lazy"} referrerPolicy="no-referrer" onError={()=>setFailed(src)}/>}
  </span>
}
export function CoverRow({url,children,compact=false}:CoverProps & {children:ReactNode;compact?:boolean}) {
  return <div className={compact?"cover-row compact":"cover-row"}>
    <Cover url={url}/>{children}
  </div>
}
const nav=[["/","总览","home"],["/heat","热度榜","heat"],["/sequel","续作观测","sequel"]] as const
export default function Layout({path,children}:{path:string;children:ReactNode}) {
  const bgm=useBgm()
  const [open,setOpen]=useState(false)
  const [music,setMusic]=useState(false)
  useEffect(()=>{
    function keys(e:KeyboardEvent) {
      if(e.key==="Escape") setMusic(false)
      if(e.target instanceof HTMLElement && e.target.closest("input,textarea,select,[contenteditable]")) return
      if((e.key==="/" || ((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==="k")) && !document.body.classList.contains("poster-open")){
        e.preventDefault(); setOpen(true)
      }
    }
    const search=()=>setOpen(true)
    window.addEventListener("keydown",keys)
    window.addEventListener("search-anime",search)
    return ()=>{window.removeEventListener("keydown",keys); window.removeEventListener("search-anime",search)}
  },[])
  useEffect(()=>{setOpen(false);setMusic(false);window.scrollTo(0,0)},[path])
  const tabs=nav.map(([url,label,icon])=><a key={url} href={"#"+url} aria-current={path===url?"page":undefined}><Icon name={icon}/>{label}</a>)
  return <div className="phone mx-auto min-h-dvh max-w-[460px] tabular-nums">
    <header><div className="flex h-14 items-center gap-1 px-3">
      <a href="#/" className="flex items-center gap-2 mr-auto">
        <svg width="34" height="34" viewBox="0 0 36 36" aria-hidden><defs><linearGradient id="brand" x2="1" y2=".6"><stop stopColor="#ff5f9e"/><stop offset=".5" stopColor="#b06cff"/><stop offset="1" stopColor="#4cc9ff"/></linearGradient></defs>
          <path d="M3 25L14 6l12 21M14 26l6-11m5-8 8 14" stroke="url(#brand)" strokeWidth="5" strokeLinecap="round" strokeLinejoin="round" fill="none"/></svg>
        <span className="leading-tight"><strong className="text-lg tracking-tight">AniHeat</strong><small className="block text-[10px] tracking-[.32em]">番剧数研所</small></span>
      </a>
      <button className="icon" aria-label="全局搜索" onClick={()=>{setMusic(false);setOpen(true)}}><Icon name="search"/></button>
      {bgm.audio}
      {bgm.track && <div className="relative">
        <button className="chip flex items-center gap-1 px-2 text-sky-300" aria-expanded={music} onClick={()=>setMusic(!music)}><Icon name="music"/>{bgm.playing?"播放中":"BGM"}</button>
        <div hidden={!music} className="absolute right-0 top-12 w-56 rounded-2xl border border-white/15 bg-[#191f38] p-4 shadow-2xl">
          <b>{bgm.track.title}</b><div className="flex items-center gap-1 mt-2">
            <canvas className="h-7 w-24" ref={bgm.waveRef}/>
            <button className="icon" aria-label={bgm.playing?"暂停":"播放"} onClick={bgm.toggle}><Icon name={bgm.playing?"pause":"play"}/></button>
            <button className="icon" aria-label="下一首" onClick={bgm.skip}><Icon name="next"/></button>
          </div>
        </div>
      </div>}
      <a className="icon" href="#/admin" aria-label="站长控制台"><Icon name="admin"/></a>
    </div></header>
    <main className="px-3.5 space-y-4">{children}</main>
    <nav className="dock flex" aria-label="主导航">{tabs}</nav>
    {open && <SearchModal close={()=>setOpen(false)}/>}
  </div>
}
