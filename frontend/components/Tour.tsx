"use client";
import { useEffect, useRef, useState } from "react";

// A short walk through the app for someone new. It only moves between screens and points: it changes no data.
export type Step = { at: string; find?: string; title: string; text: string };
const SEEN = "ws_tour_seen";

export function tourSteps(caseId: string, branchId?: string): Step[] {
  const home = `#/case/${caseId}/home`, docs = `#/case/${caseId}/documents`, doc = `#/branch/${branchId}`;
  const editor: Step[] = !branchId ? [] : [
    { at: doc, find: ".toolbar", title: "Write together", text: "Several people can edit at once. Click a paragraph to comment, see its history, rewrite it with AI or ask the client about it." },
    { at: doc, find: "[data-tour=copy]", title: "Change it safely", text: "Press “Work on my own copy”, edit that, then send it for partner approval. The official copy stays as it is until then." },
  ];
  return [
    { at: home, find: ".caseTabs", title: "One case, one place", text: "You are signed in as Maya, a partner. Documents, approvals and what the client said all sit under these tabs." },
    { at: home, find: "[aria-labelledby=h-tasks]", title: "What needs doing", text: "Home shows the tasks and anything waiting for you." },
    { at: docs, find: ".fileActions button.link", title: "Documents", text: "Files sit in folders. “Open” starts editing a draft." },
    ...editor,
    { at: `#/case/${caseId}/reviews`, find: "[data-tab=reviews]", title: "Approvals", text: "A partner sees the old and new words side by side, then approves or asks for changes." },
    { at: `#/case/${caseId}/pulse`, find: "[data-tab=pulse]", title: "Matter Pulse", text: "Shows what the client was asked, what the partner approved, and who has to act next." },
    { at: `#/case/${caseId}/context`, find: "[data-tab=context]", title: "Client instructions", text: "What the client asked for. Drafts are checked against it." },
    { at: home, title: "That’s the tour", text: "To see the other sides, sign out and pick Arjun (the editor) or Priya (the client)." },
  ];
}

// A modal <dialog> keeps the keyboard inside it, blocks clicks on the page behind, and closes on Escape.
function useModal() {
  const box = useRef<HTMLDialogElement>(null);
  useEffect(() => { const d = box.current; if (d && !d.open) d.showModal(); return () => d?.close(); }, []);
  return box;
}

export function Welcome({ onStart, onSkip }: { onStart: () => void; onSkip: () => void }) {
  const box = useModal();
  return (
    <dialog className="tour" ref={box} aria-labelledby="tour-hello" onCancel={onSkip}>
      <div className="tourDim" />
      <div className="tourCard middle">
        <h2 id="tour-hello">New here?</h2>
        <p>Take a one-minute tour of the workspace. It signs you in as a demo partner and changes nothing.</p>
        <div className="row between"><button className="quiet" onClick={onSkip}>Skip</button><button autoFocus onClick={onStart}>Show me around</button></div>
      </div>
    </dialog>
  );
}

export const tourSeen = () => { try { return !!localStorage.getItem(SEEN); } catch { return true; } };
export const markTourSeen = () => { try { localStorage.setItem(SEEN, "1"); } catch { /* private mode: it will be offered again */ } };

// where the card goes: next to what it points at, docked on a small screen
function place(r: number[] | null): React.CSSProperties | undefined {
  if (!r) return undefined;
  const [x, y, , h] = r, room = 230;
  if (window.innerWidth < 600) return y > window.innerHeight / 2 ? { top: 12, left: 12 } : { bottom: 12, left: 12 };
  const left = Math.max(12, Math.min(x, document.documentElement.clientWidth - 332));      // without the scrollbar
  if (y + h + room < window.innerHeight) return { left, top: y + h + 14 };
  if (y > room) return { left, bottom: window.innerHeight - y + 14 };
  return { left, bottom: 16 };
}

export default function Tour({ steps, onClose }: { steps: Step[]; onClose: (finished: boolean) => void }) {
  const [i, setI] = useState(0);
  const [rect, setRect] = useState<number[] | null>(null);
  const box = useModal();
  const next = useRef<HTMLButtonElement>(null);
  const step = steps[i], last = i === steps.length - 1;

  useEffect(() => {
    window.location.hash = step.at;
    next.current?.focus({ preventScroll: true });
    setRect(null);
    let shown = false;
    // screens load at their own speed, so keep looking for the thing to point at
    const look = () => {
      const el = step.find ? document.querySelector(step.find) : null;
      if (!el) return setRect(null);
      if (!shown) {
        shown = true;
        const tall = window.innerWidth < 600 && el.getBoundingClientRect().height > window.innerHeight * .4;     // show its top, above the docked card
        el.scrollIntoView({ block: tall ? "start" : "center" });
        if (tall) window.scrollBy(0, -70);                                                                        // clear of the top bar
      }
      const b = el.getBoundingClientRect(), now = [b.x, b.y, b.width, b.height].map(Math.round);
      setRect((old) => (old && old.join() === now.join() ? old : now));
    };
    look();
    const t = setInterval(look, 200);
    return () => clearInterval(t);
  }, [step]);

  return (
    <dialog className="tour" ref={box} aria-labelledby="tour-title" onCancel={() => onClose(false)}>
      {rect ? <div className="tourSpot" style={{ left: rect[0] - 6, top: rect[1] - 6, width: rect[2] + 12, height: rect[3] + 12 }} /> : <div className="tourDim" />}
      <div className={"tourCard" + (rect ? "" : " middle")} style={place(rect)} aria-live="polite">
        <div className="small">Step {i + 1} of {steps.length}</div>
        <h2 id="tour-title">{step.title}</h2>
        <p>{step.text}</p>
        <div className="row between">
          {last ? <span /> : <button className="quiet" onClick={() => onClose(false)}>Skip tour</button>}
          <span className="row">
            {i > 0 && <button className="ghost" onClick={() => setI(i - 1)}>Back</button>}
            <button ref={next} onClick={() => (last ? onClose(true) : setI(i + 1))}>{last ? "Finish" : "Next"}</button>
          </span>
        </div>
      </div>
    </dialog>
  );
}
