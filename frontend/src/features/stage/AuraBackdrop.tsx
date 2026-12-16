import { useEffect, useState } from "react"

type Layers = { urls: (string | null)[]; active: number }

export function AuraBackdrop({ url, fixed = false }: { url: string | null; fixed?: boolean }) {
  const [layers, setLayers] = useState<Layers>({ urls: [null, null], active: 0 })
  useEffect(() => {
    let live = true
    function reveal(src: string | null) {
      if (!live) return
      setLayers(prev => {
        if (prev.urls[prev.active] === src) return prev
        const active = 1 - prev.active
        const urls = [...prev.urls]
        urls[active] = src
        return { urls, active }
      })
    }
    if (!url) { reveal(null); return }
    const image = new Image()
    image.referrerPolicy = "no-referrer"
    image.onload = () => reveal(url)
    image.onerror = () => reveal(null)
    image.src = url
    return () => { live = false }
  }, [url])

  return <div aria-hidden="true" className={"aura" + (fixed ? " aura-fixed" : "")}>
    {layers.urls.map((src, i) => <div key={i} className={i === layers.active ? "lit" : ""}>
      {src && <img src={src} alt="" referrerPolicy="no-referrer" />}
    </div>)}
  </div>
}
