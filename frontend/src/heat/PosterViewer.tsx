import { useEffect, useRef, useState } from "react";

type View = { s: number; x: number; y: number };
const MAX_SCALE = 5;

/** 全屏看榜单。一根手指或鼠标按住拖动，轻点一下关闭。双指捏合缩放；电脑上没有第二根手指，用滚轮缩放。 */
export default function PosterViewer({ src, onClose }: { src: string; onClose: () => void }) {
  const boxRef = useRef<HTMLDivElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  const [view, setView] = useState<View>({ s: 1, x: 0, y: 0 });
  const [failed, setFailed] = useState(false);
  const viewRef = useRef(view);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  // 看大图时隐藏右上角 BGM（只隐藏，不停播）
  useEffect(() => {
    const escape = (e: KeyboardEvent) => { if (e.key === "Escape") closeRef.current(); };
    document.body.classList.add("poster-open");
    window.addEventListener("keydown", escape);
    return () => {
      document.body.classList.remove("poster-open");
      window.removeEventListener("keydown", escape);
    };
  }, []);
  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    const pts = new Map<number, { x: number; y: number }>();
    let start: View = { s: 1, x: 0, y: 0 };
    let p0 = { x: 0, y: 0 };
    let dist0 = 1;
    let moved = false;
    let multi = false;
    let t0 = 0;

    const center = () => {
      const r = box.getBoundingClientRect();
      return { cx: r.left + r.width / 2, cy: r.top + r.height / 2, w: r.width, h: r.height };
    };
    const clamp = (v: View): View => {
      const img = imgRef.current;
      const { w, h } = center();
      const iw = (img?.offsetWidth ?? w) * v.s;
      const ih = (img?.offsetHeight ?? h) * v.s;
      const mx = Math.max(0, (iw - w) / 2);
      const my = Math.max(0, (ih - h) / 2);
      return { s: v.s, x: Math.min(mx, Math.max(-mx, v.x)), y: Math.min(my, Math.max(-my, v.y)) };
    };
    const apply = (v: View) => {
      viewRef.current = v;
      setView(v);
    };
    const pair = () => {
      const [a, b] = [...pts.values()];
      return { m: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }, dist: Math.hypot(a.x - b.x, a.y - b.y) || 1 };
    };
    const pinchFrom = () => {
      const { m, dist } = pair();
      const { cx, cy } = center();
      start = viewRef.current;
      p0 = { x: m.x - cx, y: m.y - cy };
      dist0 = dist;
    };

    const onDown = (e: PointerEvent) => {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
      try { box.setPointerCapture(e.pointerId); } catch { /* 指针已经结束时忽略 */ }
      if (pts.size >= 2) {
        multi = true;
        moved = true;
        pinchFrom();
        return;
      }
      multi = false;
      moved = false;
      t0 = Date.now();
      start = viewRef.current;
      p0 = { x: e.clientX, y: e.clientY };
    };
    const onMove = (e: PointerEvent) => {
      if (!pts.has(e.pointerId)) return;
      pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pts.size >= 2) {
        const { m, dist } = pair();
        const { cx, cy } = center();
        const s = Math.min(MAX_SCALE, Math.max(1, (start.s * dist) / dist0));
        const k = s / start.s;
        apply(clamp({ s, x: m.x - cx - (p0.x - start.x) * k, y: m.y - cy - (p0.y - start.y) * k }));
        return;
      }
      const dx = e.clientX - p0.x;
      const dy = e.clientY - p0.y;
      if (Math.hypot(dx, dy) > 8) moved = true;
      if (moved) apply(clamp({ s: start.s, x: start.x + dx, y: start.y + dy }));
    };
    const onUp = (e: PointerEvent) => {
      if (!pts.has(e.pointerId)) return;
      pts.delete(e.pointerId);
      try {
        if (box.hasPointerCapture(e.pointerId)) box.releasePointerCapture(e.pointerId);
      } catch { /* 指针已经结束时忽略 */ }
      if (pts.size === 1) {
        const p = [...pts.values()][0];
        start = viewRef.current;
        p0 = { x: p.x, y: p.y };
        return;
      }
      if (pts.size === 0 && !multi && !moved && Date.now() - t0 < 350) closeRef.current();
    };
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const cur = viewRef.current;
      const s = Math.min(MAX_SCALE, Math.max(1, cur.s * Math.exp(-e.deltaY * 0.0015)));
      const { cx, cy } = center();
      const px = e.clientX - cx;
      const py = e.clientY - cy;
      const k = s / cur.s;
      apply(clamp({ s, x: px - (px - cur.x) * k, y: py - (py - cur.y) * k }));
    };

    box.addEventListener("pointerdown", onDown);
    box.addEventListener("pointermove", onMove);
    box.addEventListener("pointerup", onUp);
    box.addEventListener("pointercancel", onUp);
    box.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      box.removeEventListener("pointerdown", onDown);
      box.removeEventListener("pointermove", onMove);
      box.removeEventListener("pointerup", onUp);
      box.removeEventListener("pointercancel", onUp);
      box.removeEventListener("wheel", onWheel);
    };
  }, []);

  return (
    <div
      ref={boxRef}
      data-own-pointer
      className="fixed inset-0 z-40 flex items-center justify-center overflow-hidden bg-black/95 [touch-action:none]"
      role="dialog"
      aria-label="点任意位置关闭"
    >
      {failed ? <p role="alert">海报加载失败，点按返回</p> : <img
        onError={() => setFailed(true)}
        ref={imgRef}
        src={src}
        alt="排行榜"
        draggable={false}
        className="block w-full max-w-4xl max-h-dvh object-contain select-none"
        style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.s})` }}
      />}
    </div>
  );
}

