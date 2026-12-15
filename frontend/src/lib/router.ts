import {useSyncExternalStore} from "react"
function subscribe(fn:()=>void) {
  window.addEventListener("hashchange",fn)
  return ()=>window.removeEventListener("hashchange",fn)
}
export function useRoute() {
  const hash=useSyncExternalStore(subscribe,()=>location.hash || "#/")
  const [path,params]=hash.slice(1).split("?")
  return {path:path||"/",params:new URLSearchParams(params)}
}
export const animeLink=(id:number)=>"#/anime/"+id