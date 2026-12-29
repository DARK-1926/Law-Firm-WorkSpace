"use client";
import { useEffect, useRef, useState } from "react";

// A short walk through the app for someone new. It only moves between screens and points: it changes no data.
// find: what to point at. press: a button that only switches what is shown, pressed on arriving.
export type Step = { at: string; find?: string; press?: string; title: string; text: string };
const SEEN = "ws_tour_seen";

// Each role is shown only what it can use; the rules match the screens (an invited reviewer reads and comments).
export type Who = { name: string; role: string; caseId?: string; branchId?: string };
const ROLE: Record<string, string> = { partner: "a partner", editor: "an editor", invited_reviewer: "an outside reviewer" };

export function tourSteps({ name, role, caseId, branchId }: Who): Step[] {
  if (role === "client") return [
    { at: "#/", find: ".band", title: "Your page", text: `You are signed in as ${name}, the client. You see only the questions your lawyers send you: no files, drafts or notes.` },
    { at: "#/", find: ".content .box, .content .empty", title: "Answering", text: "Each question shows the exact wording it is about. Answer yes, no, or ask for clarification with a note. Your answer applies to those words only." },
    { at: "#/", title: "That’s the tour", text: "To send a question here, sign in as Arjun, open the agreement, click a paragraph and press “Ask client”." },
  ];
  const partner = role === "partner", reviewer = role === "invited_reviewer";
  const on = (tab: string) => `#/case/${caseId}/${tab}`, home = on("home"), docs = on("documents"), doc = `#/branch/${branchId}`;
  const panel = (tab: string, title: string, text: string): Step => ({ at: doc, find: ".side", press: `[data-side=${tab}]`, title, text });

  const editor: Step[] = !branchId ? [] : reviewer ? [
    { at: doc, find: "[data-tour=readonly]", title: "Read, don’t edit", text: "You can read this draft and comment on it. You cannot change the words." },
    panel("comments", "Comments", "Click a paragraph, press “Comment” and mention a colleague. The firm’s private comments are not shown to you."),
    panel("history", "History", "Who changed what, and when."),
  ] : [
    { at: doc, find: ".toolbar", title: "Write together", text: "Several people can edit at once, and you see who is in which paragraph. Drag a paragraph to move it." },
    { at: doc, find: ".toolbar .tool.ask", title: "Ask the client", text: "Click a paragraph, then “Ask client”. The client sees only that wording and answers yes or no." },
    panel("comments", "Comments", "Comment on a paragraph or on selected words, and mention a colleague. “Firm only” hides it from outside reviewers."),
    panel("ai", "AI rewrite", "Select a sentence and ask for a rewrite. Nothing changes until you accept, and a reply to text that has since changed is refused. This demo uses prepared replies."),
    panel("history", "History", "Who changed what and when. Save named versions and compare them word by word."),
    { at: doc, find: "[data-tour=copy]", title: "Change it safely", text: "Press “Work on my own copy”, edit that, then send it for partner approval. The official copy stays as it is until then." },
    { at: doc, find: ".statusbar .menu summary", title: "Export and offline", text: "Download the draft as Word here, or try offline mode: your typing is kept and sent when you are back." },
  ];

  const approvals = partner ? "You see the old and new words side by side, then approve or ask for changes. If two people changed the same paragraph, someone chooses and says why."
    : reviewer ? "What is waiting for a partner, with the old and new words side by side. You cannot approve."
    : "You send your draft here; a partner approves it or asks for changes. If two people changed the same paragraph, someone chooses and says why.";

  return [
    { at: home, find: ".caseTabs", title: "One case, one place", text: `You are signed in as ${name}, ${ROLE[role] || role}. ${reviewer ? "You were invited to this case only, to read and comment." : "Documents, approvals and what the client said all sit under these tabs."}` },
    { at: home, find: "[aria-labelledby=h-tasks]", title: "What needs doing", text: "Home shows the tasks and anything waiting for you." },
    { at: home, find: "[data-tour=search]", title: "Search", text: "Finds words in this case’s files, drafts and activity. Other cases never show up." },
    { at: docs, find: ".fileActions button.link", title: "Documents", text: reviewer ? "Files sit in folders. “Open” shows a draft." : "Files sit in folders. “Open” starts editing a draft." },
    ...(reviewer ? [] : [{ at: docs, find: "[data-tour=upload]", title: "Upload", text: "Add Word or PDF files. A new version keeps the old one, and each file’s ⋯ menu downloads, moves or archives it." }]),
    ...editor,
    { at: on("reviews"), find: "[data-tab=reviews]", title: "Approvals", text: approvals },
    ...(reviewer ? [] : [
      { at: on("pulse"), find: "[data-tab=pulse]", title: "Matter Pulse", text: "Shows what the client was asked, what the partner approved, and who has to act next." },
      { at: on("context"), find: "[data-tab=context]", title: "Client instructions", text: "What the client asked for. Drafts are checked against it." },
    ]),
    { at: on("review-table"), find: ".rt", title: "Values to check", text: "Liability cap, notice period and dates pulled from the files. Each one opens its source sentence; a missing value stays “unknown”." },
    { at: on("team"), find: "[data-tour=team]", title: "Team", text: partner ? "You invite people and remove access here. Each role sees only what it should." : "Who is on this case, and their role. Only a partner can invite or remove people." },
    { at: on("activity"), find: "[data-tour=activity]", title: "Activity", text: "A record of who did what, and when." },
    { at: home, title: "That’s the tour", text: "To see another side, sign out and press “Take the tour” to pick a different role." },
  ];
}

// A modal <dialog> keeps the keyboard inside it, blocks clicks on the page behind, and closes on Escape.
function useModal() {
  const box = useRef<HTMLDialogElement>(null);
  useEffect(() => { const d = box.current; if (d && !d.open) d.showModal(); return () => d?.close(); }, []);
  return box;
}

const CHOICES = [["maya", "Partner", "approves changes"], ["arjun", "Editor", "drafts documents"], ["kabir", "Outside reviewer", "reads and comments"], ["priya", "Client", "answers questions"]];

export function Welcome({ onPick, onSkip }: { onPick: (user: string) => void; onSkip: () => void }) {
  const box = useModal();
  return (
    <dialog className="tour" ref={box} aria-labelledby="tour-hello" onCancel={onSkip}>
      <div className="tourDim" />
      <div className="tourCard middle">
        <h2 id="tour-hello">New here?</h2>
        <p>Take a short tour. It changes nothing. Who do you want to see it as?</p>
        <div className="tourRoles">{CHOICES.map(([user, label, does], i) => <button key={user} autoFocus={i === 0} className="ghost" onClick={() => onPick(user)}><b>{label}</b><span>{does}</span></button>)}</div>
        <button className="quiet" onClick={onSkip}>Skip</button>
      </div>
    </dialog>
  );
}

export const tourSeen = () => { try { return !!localStorage.getItem(SEEN); } catch { return true; } };
export const markTourSeen = () => { try { localStorage.setItem(SEEN, "1"); } catch { /* private mode: it will be offered again */ } };

// where the card goes: next to what it points at, docked on a small screen
function place(r: number[] | null): React.CSSProperties | undefined {
  if (!r) return undefined;
  const [x, y, , h] = r, room = 270;                   // the tallest card plus its gap
  if (window.innerWidth < 600) return y > window.innerHeight / 2 ? { top: 12, left: 12 } : { bottom: 12, left: 12 };
  const left = Math.max(12, Math.min(x, document.documentElement.clientWidth - 332));      // without the scrollbar
  if (y + h + room < window.innerHeight) return { left, top: y + h + 14 };
  if (y > room) return { left, bottom: window.innerHeight - y + 14 };
  if (x > 360) return { left: x - 346, top: Math.max(12, Math.min(y, window.innerHeight - room - 20)) };     // beside a tall panel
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
      if (!el || !el.getClientRects().length) return setRect(null);
      const at = el.getBoundingClientRect();
      const lost = at.top > window.innerHeight - 40 || at.bottom < 40;       // content that loaded late pushed it away
      if (!shown || lost) {
        if (!shown && step.press) document.querySelector<HTMLElement>(step.press)?.click();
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
      {rect ? <div key="spot" className="tourSpot" style={{ left: rect[0] - 6, top: rect[1] - 6, width: rect[2] + 12, height: rect[3] + 12 }} /> : <div key="dim" className="tourDim" />}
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
