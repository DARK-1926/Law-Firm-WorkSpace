"use client";
import { useEffect, useState } from "react";
import { api, fmtTime } from "../lib/api";

const ANSWERED: Record<string, string> = { yes: "You confirmed this wording", no: "You did not confirm it", clarify: "You asked for clarification" };

// Everything a client can see: the questions sent to them, and the words each question is about. Nothing else.
export default function ClientQuestions() {
  const [list, setList] = useState<any[] | null>(null);
  const [err, setErr] = useState("");
  const load = () => api("/api/client/questions").then((x) => { setList(x); setErr(""); }).catch((e: any) => setErr(e.message));
  useEffect(() => { load(); const t = setInterval(load, 6000); return () => clearInterval(t); }, []);
  const waiting = (list || []).filter((q) => !q.answer), done = (list || []).filter((q) => q.answer);

  return (
    <div className="shell">
      <header className="band big"><div><span className="eyebrow">Client view</span><h1>Questions <em>for you</em></h1><p>Your legal team asks about exact wording. Your answer applies to the words shown with the question.</p></div></header>
      <div className="desk">
      <div className="deskHead"><span className="dot" aria-hidden="true" /><b>Your questions</b></div>
      <div className="content">
        {err && <div className="banner danger" role="alert">{err}</div>}
        {list && waiting.length === 0 && <p className="empty">Nothing is waiting for your answer.</p>}
        {waiting.map((q) => <Question key={q.id} q={q} onDone={load} />)}
        {done.length > 0 && <>
          <h3>Answered</h3>
          {done.map((q) => <div key={q.id} className="box">
            <div className="small">{q.matter} · {q.asked_by}</div>
            <b>{q.question}</b>
            <blockquote className="wording">{q.wording}</blockquote>
            <div><span className={"chip " + (q.answer === "yes" ? "ok" : q.answer === "no" ? "bad" : "unk")}>{ANSWERED[q.answer]}</span> <span className="small">{fmtTime(q.answered_at)}</span></div>
            {q.note && <div className="small">Your note: {q.note}</div>}
          </div>)}
        </>}
      </div>
      </div>
    </div>
  );
}

function Question({ q, onDone }: { q: any; onDone: () => void }) {
  const [note, setNote] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const send = async (answer: string) => {
    if (answer === "clarify" && !note.trim()) { setErr("Write what is unclear, then press it again."); return; }
    setBusy(true); setErr("");
    try { await api(`/api/client/questions/${q.id}/answer`, { body: { answer, note } }); }
    catch (e: any) { setErr(e.message); }
    setBusy(false);
    onDone();
  };
  return (
    <div className="box">
      <div className="small">{q.matter} · {q.asked_by} · {fmtTime(q.asked_at)}</div>
      <b>{q.question}</b>
      <blockquote className="wording">{q.wording}</blockquote>
      <textarea rows={2} maxLength={500} aria-label="Note" placeholder="Add a note (needed if you ask for clarification)" value={note} onChange={(e) => setNote(e.target.value)} />
      {err && <div className="banner danger" role="alert">{err}</div>}
      <div className="row">
        <button disabled={busy} onClick={() => send("yes")}>Yes, I confirm this wording</button>
        <button className="ghost" disabled={busy} onClick={() => send("no")}>No, I do not confirm it</button>
        <button className="ghost" disabled={busy} onClick={() => send("clarify")}>I need clarification</button>
      </div>
    </div>
  );
}
