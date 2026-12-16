import { createContext, useContext, useEffect, useLayoutEffect, useState } from "react"

export const AuraContext = createContext<(url: string | null) => void>(() => {})

export function useAura(url: string | null) {
  const setCover = useContext(AuraContext)
  useLayoutEffect(() => {
    setCover(url)
    return () => setCover(null)
  }, [setCover, url])
}

type Layers = { urls: (string | null)[]; active: number; visible: boolean }

export function AuraBackdrop({ url, fixed = false }: { url: string | null; fixed?: boolean }) {
  const [layers, setLayers] = useState<Layers>({ urls: [null, null], active: 0, visible: false })
  useEffect(() => {
    let live = true
    function reveal(src: string | null) {
      if (!live) return
      setLayers(prev => {
        // Keep the fading image in place so a late cover can use the other layer.
        if (!src) return prev.visible ? { ...prev, visible: false } : prev
        if (prev.urls[prev.active] === src) return prev.visible ? prev : { ...prev, visible: true }
        const active = 1 - prev.active
        const urls = [...prev.urls]
        urls[active] = src
        return { urls, active, visible: true }
      })
    }
    // Bridge short gaps while a lazy route or its data loads.
    if (!url) {
      const timer = window.setTimeout(() => reveal(null), 160)
      return () => window.clearTimeout(timer)
    }
    const image = new Image()
    image.referrerPolicy = "no-referrer"
    image.decoding = "async"
    const timeout = window.setTimeout(() => reveal(null), 900)
    image.onload = async () => {
      try { await image.decode() } catch { /* Loaded images can still be displayed. */ }
      window.clearTimeout(timeout)
      reveal(url)
    }
    image.onerror = () => { window.clearTimeout(timeout); reveal(null) }
    image.src = url
    return () => {
      live = false
      window.clearTimeout(timeout)
      image.onload = image.onerror = null
    }
  }, [url])

  return <div aria-hidden="true" className={"aura" + (fixed ? " aura-fixed" : "")}>
    {layers.urls.map((src, i) => <div key={i} className={layers.visible && i === layers.active ? "lit" : ""}>
      {src && <img src={src} decoding="async" alt="" referrerPolicy="no-referrer" />}
    </div>)}
  </div>
}
