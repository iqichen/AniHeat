import { useLayoutEffect, useRef } from "react"
import { createPortal } from "react-dom"
import { X } from "lucide-react"
import { useActiveCharacter } from "../features/character/CharacterProvider"
import SearchBox from "../features/search/SearchBox"

export default function SearchModal({ close }: { close: () => void }) {
  const character = useActiveCharacter()
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    dialog.showModal()
    dialog.querySelector<HTMLInputElement>("input")?.focus({ preventScroll: true })
    return () => dialog.close()
  }, [character])
  if (character) return null
  return createPortal(<dialog ref={ref} className="search-backdrop" aria-label="全局搜索"
    onKeyDown={e => {
      if (e.key !== "Escape" || e.nativeEvent.isComposing) return
      e.preventDefault()
      close()
    }}
    onCancel={close} onClick={e => { if (e.target === e.currentTarget) close() }}>
    <div className="search-dropdown">
      <div className="search-drop-top">
        <SearchBox />
        <button type="button" className="search-drop-close" aria-label="关闭搜索" onClick={close}>
          <X size={18} />
        </button>
      </div>
    </div>
  </dialog>, document.body)
}
