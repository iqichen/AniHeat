import { useLayoutEffect, useId, useRef, type ReactNode } from "react"
import { createPortal } from "react-dom"
import { X } from "lucide-react"

export default function BottomSheet({ title, header, children, onClose, className = "" }: {
  className?: string; title: string; header?: ReactNode; children: ReactNode; onClose: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()
  const origin = useRef<{ pointer: number; y: number } | null>(null)
  useLayoutEffect(() => {
    const dialog = ref.current!
    if (!dialog.open) dialog.showModal()
    return () => dialog.close()
  }, [])
  return createPortal(<dialog className={"sheet " + className} ref={ref}
    aria-labelledby={header ? undefined : id} aria-label={header ? title : undefined} onCancel={onClose}
    onClick={e => { if (e.target === e.currentTarget) onClose() }}>
    <section>
      <header onPointerDown={e => {
        if (!e.isPrimary || e.button !== 0 || (e.target as Element).closest("button, input, label, a")) return
        origin.current = { pointer: e.pointerId, y: e.clientY }
        e.currentTarget.setPointerCapture(e.pointerId)
      }} onPointerMove={e => {
        if (origin.current?.pointer === e.pointerId)
          ref.current!.style.translate = "0 " + Math.max(0, e.clientY - origin.current.y) + "px"
      }} onLostPointerCapture={() => {
        origin.current = null
        if (ref.current) ref.current.style.translate = ""
      }} onPointerUp={e => {
        if (origin.current?.pointer !== e.pointerId) return
        const dy = e.clientY - origin.current.y
        origin.current = null
        ref.current!.style.translate = ""
        if (dy > 65) onClose()
      }}>
        {header ?? <h2 id={id}>{title}</h2>}
        <button className="icon" aria-label="关闭" onClick={onClose}><X /></button>
      </header>
      <div className="sheet-body">{children}</div>
    </section>
  </dialog>, document.body)
}
