import { useLayoutEffect, useRef } from "react"
import { createPortal } from "react-dom"
import { X } from "lucide-react"
import SearchBox from "../features/search/SearchBox"

export default function SearchModal({ close }: { close: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    dialog.querySelector<HTMLInputElement>("input")?.focus({ preventScroll: true })
    return () => dialog.close()
  }, [])
  return createPortal(<dialog ref={ref} className="search-backdrop" aria-label="全局搜索"
    onCancel={close} onClick={e => { if (e.target === e.currentTarget) close() }}>
    <div className="search-dropdown">
      <div className="search-drop-top">
        <SearchBox close={close} />
        <button type="button" className="search-drop-close" aria-label="关闭搜索" onClick={close}>
          <X size={18} />
        </button>
      </div>
    </div>
  </dialog>, document.body)
}
