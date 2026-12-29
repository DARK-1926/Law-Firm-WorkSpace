"use client";
// Dragging a paragraph by its handle. Pointer events, so it works with a mouse and with a finger.
// Nothing changes until the paragraph is dropped, so one drag is one save.
import { useEffect, useRef, useState } from "react";

export type Drag = { id: string; over: string | null; after: boolean };

export function useBlockDrag(ids: string[], drop: (id: string, targetId: string, after: boolean) => void) {
  const [drag, setDrag] = useState<Drag | null>(null);
  const live = useRef<Drag | null>(null);
  const list = useRef(ids); list.current = ids;            // another person's edit may change the list mid-drag
  const done = useRef(drop); done.current = drop;
  const y = useRef(0);
  const from = useRef(0);
  const moved = useRef(false);                             // a press or tap on the handle moves nothing
  const finger = useRef(0);                                // only the pointer that started the drag steers it

  const show = (d: Drag | null) => { live.current = d; setDrag(d); };

  const aim = () => {
    const d = live.current;
    if (!d) return;
    let over: string | null = null, after = false;
    for (const id of list.current) {
      const box = document.getElementById("blk-" + id)?.getBoundingClientRect();
      if (!box) continue;
      over = id; after = y.current > box.top + box.height / 2;
      if (y.current < box.bottom) break;                    // the first paragraph that ends below the pointer
    }
    if (over !== d.over || after !== d.after) show({ ...d, over, after });
  };

  const active = !!drag;
  useEffect(() => {
    if (!active) return;
    let frame = 0;
    const scroll = () => {                                  // near the top or bottom of the window the page scrolls along
      const step = !moved.current ? 0 : y.current < 140 ? -12 : y.current > window.innerHeight - 70 ? 12 : 0;
      if (step) { window.scrollBy(0, step); aim(); }
      frame = requestAnimationFrame(scroll);
    };
    const move = (e: PointerEvent) => {
      if (e.pointerId !== finger.current) return;
      y.current = e.clientY;
      if (Math.abs(e.clientY - from.current) > 5) moved.current = true;
      if (moved.current) aim();
    };
    const up = (e: PointerEvent) => { if (e.pointerId !== finger.current) return; const d = live.current; show(null); if (d?.over) done.current(d.id, d.over, d.after); };
    const cancel = () => show(null);
    const lost = (e: PointerEvent) => { if (e.pointerId === finger.current) cancel(); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") cancel(); };
    window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", lost); window.addEventListener("keydown", key);
    frame = requestAnimationFrame(scroll);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", lost); window.removeEventListener("keydown", key);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active]);

  const start = (id: string) => (e: React.PointerEvent) => {
    if (e.button !== 0 || (live.current && e.pointerId !== finger.current)) return;
    finger.current = e.pointerId;
    e.preventDefault();
    y.current = from.current = e.clientY;
    moved.current = false;
    show({ id, over: null, after: false });
  };
  return { drag, start };
}
