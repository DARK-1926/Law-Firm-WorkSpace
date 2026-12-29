"use client";
import { useEffect, useRef } from "react";
import Icon from "../lib/icons";

// A small "more actions" list. It closes when something in it is picked, on Escape, or on a press anywhere else.
export default function Menu({ label, text, on, children }: { label: string; text?: string; on?: boolean; children: React.ReactNode }) {
  const box = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    const shut = () => box.current?.removeAttribute("open");
    const outside = (e: Event) => { if (!box.current?.contains(e.target as Node)) shut(); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") shut(); };
    document.addEventListener("pointerdown", outside); document.addEventListener("keydown", key);
    return () => { document.removeEventListener("pointerdown", outside); document.removeEventListener("keydown", key); };
  }, []);
  return (
    <details className={"menu" + (on ? " on" : "")} name="rowmenu" ref={box}>
      <summary className={text ? "text" : undefined} aria-label={label} title={label}>{text ? <>{text} ▾</> : <Icon name="more" size={18} />}</summary>
      <div onClick={(e) => { if ((e.target as HTMLElement).closest("button")) box.current?.removeAttribute("open"); }}>{children}</div>
    </details>
  );
}
