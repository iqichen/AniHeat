import { useEffect, useId, useRef, type ReactNode } from "react"
import { createPortal } from "react-dom"
import { X } from "lucide-react"

export default function BottomSheet({ title, header, children, onClose, className = "" }: {
  className?: string; title: string; header?: ReactNode; children: ReactNode; onClose: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()
  const origin = useRef(0)
  useEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])
  return createPortal(<dialog className={"sheet " + className} ref={ref}
    aria-labelledby={header ? undefined : id} aria-label={header ? title : undefined} onCancel={onClose}
    onClick={e => { if (e.target === e.currentTarget) onClose() }}>
    <section>
      <header onPointerDown={e => {
        origin.current = e.clientY
        if (!(e.target as Element).closest("button, input, label")) e.currentTarget.setPointerCapture(e.pointerId)
      }} onPointerMove={e => {
        if (e.currentTarget.hasPointerCapture(e.pointerId))
          ref.current!.style.translate = "0 " + Math.max(0, e.clientY - origin.current) + "px"
      }} onPointerCancel={() => { ref.current!.style.translate = "" }}
        onPointerUp={e => {
          ref.current!.style.translate = ""
          if (e.clientY - origin.current > 65) onClose()
        }}>
        {header ?? <h2 id={id}>{title}</h2>}
        <button className="icon" aria-label="关闭" onClick={onClose}><X /></button>
      </header>
      <div className="sheet-body">{children}</div>
    </section>
  </dialog>, document.body)
}
