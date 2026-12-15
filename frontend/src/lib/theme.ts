export const VERSION = "2.0.0"
export const GLOW="bg-linear-to-r from-[#ff5f9e] via-[#b06cff] to-[#4cc9ff]"
export const kinds={anime:"番剧",male:"男角色",female:"女角色"}
export const colors={anime:"#b06cff",male:"#4cc9ff",female:"#ff5f9e"}
export const num=(n?:number|null)=>n==null ? "—" : n.toLocaleString("zh-CN",{maximumFractionDigits:2})
export const pct=(n?:number|null)=>n==null ? "—" : (n*100).toFixed(1)+"%"
export const title=(r:{nameCn?:string;nameJp?:string;titleRaw?:string;title?:string;name?:string})=>r.nameCn||r.titleRaw||r.title||r.name||r.nameJp||"未命名"
export function seasonName(s:string) {
  const [year,month]=s.split("-")
  return year+" 年 "+Number(month)+" 月"
}
