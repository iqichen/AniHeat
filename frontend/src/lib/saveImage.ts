export const isIOS=()=>/iPhone|iPad|iPod/i.test(navigator.userAgent) || (navigator.platform==="MacIntel" && navigator.maxTouchPoints>1)
const files=(blob:Blob,name:string)=>[new File([blob],name,{type:blob.type})]
export function canShareImage(blob:Blob,name:string) {
  return navigator.canShare?.({files:files(blob,name)}) ?? false
}
export async function shareBlob(blob:Blob,name:string) {
  try { await navigator.share({files:files(blob,name)}); return "shared" }
  catch(e) { return e instanceof DOMException && e.name==="AbortError" ? "cancelled" : "failed" }
}
export function downloadBlob(blob:Blob,name:string) {
  if (/MicroMessenger/i.test(navigator.userAgent)) return "wechat"
  const a=document.createElement("a")
  a.href=URL.createObjectURL(blob)
  a.download=name
  document.body.append(a)
  a.click()
  a.remove()
  setTimeout(()=>URL.revokeObjectURL(a.href),60000)
  return "downloaded"
}