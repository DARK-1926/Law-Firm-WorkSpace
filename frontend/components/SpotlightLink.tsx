"use client";
// Trimmed adaptation of "SpotlightCard" from React Bits (https://github.com/DavidHDev/react-bits):
// a link whose border lights up under the pointer. Only the border light is kept.
// Copyright (c) 2026 David Haz. MIT + Commons Clause; full text in THIRD_PARTY_NOTICES.md.
import type { PointerEvent, ReactNode } from "react";

export default function SpotlightLink({ href, className = "", children }: { href: string; className?: string; children: ReactNode }) {
  const follow = (e: PointerEvent<HTMLAnchorElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    e.currentTarget.style.setProperty("--x", `${e.clientX - box.left}px`);
    e.currentTarget.style.setProperty("--y", `${e.clientY - box.top}px`);
  };
  return (
    <a href={href} className={"spot " + className} onPointerMove={follow}>
      {children}
      <span className="spotEdge" aria-hidden="true" />
    </a>
  );
}
