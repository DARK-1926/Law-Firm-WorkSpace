"use client";
import { useEffect, useRef, useState } from "react";
import { api, fmtTime } from "../lib/api";

const MODES: [string, string][] = [
  ["NORMAL", "Normal - reply arrives by itself"], ["DELAYED_RESULT", "Delayed reply (held until you release it)"],
  ["DUPLICATE_RESULT", "Duplicate reply"], ["CANCELLED", "Reply arrives after cancel"], ["RETRY_OLD_REPLY", "Old attempt replies after retry"],
  ["ACCESS_REMOVED", "Access removed before reply"], ["CONTEXT_REMOVED", "Case instruction deleted before reply"], ["FAILED", "Provider fails first time"],
];
const STATE_LABEL: any = { queued: "Queued", running: "Running", failed: "Failed", waiting_for_review: "Waiting for your review", completed: "Completed", cancelled: "Cancelled" };

export default function AIPanel({ branchId, selection, caseInfo, canEdit, onChanged }: { branchId: string; selection: any; caseInfo: any; canEdit: boolean; onChanged: () => void }) {
  const [instr, setInstr] = useState("Make this clause clearer without changing the liability amount.");
  const [mode, setMode] = useState("NORMAL");
  const [service, setService] = useState("demo");
  const gemini = !!(caseInfo?.ai_gemini?.configured && caseInfo?.ai_gemini?.allowed);
  const provider = gemini ? service : "demo";
  const [req, setReq] = useState<any>(null);
  const [err, setErr] = useState("");
  const [fb, setFb] = useState("");
  const timer = useRef<any>(null);
  const card = useRef<HTMLDivElement>(null);
  const [past, setPast] = useState<any[]>([]);
  // keep the request card (and its buttons) in view when it appears or changes state
  useEffect(() => { card.current?.scrollIntoView({ block: "nearest" }); }, [req?.id, req?.state]);

  const load = async (id: string) => { try { setReq(await api(`/api/ai/${id}`)); } catch (e: any) { setErr(e.message); if (e.code === "access_revoked") setReq(null); } };
  useEffect(() => {
    clearInterval(timer.current);
    if (req && ["queued", "running"].includes(req.state)) timer.current = setInterval(() => load(req.id), 900);
    return () => clearInterval(timer.current);
    // eslint-disable-next-line
  }, [req?.id, req?.state]);

  // requests live on the server: reopen the newest one, whichever panel or tab was open in between
  useEffect(() => {
    api(`/api/branches/${branchId}/ai`).then((l: any[]) => { setPast(l); if (l[0] && !req) load(l[0].id); }).catch(() => {});
    // eslint-disable-next-line
  }, [branchId, req?.id, req?.state]);

  const start = async () => {
    setErr("");
    try { const r = await api(`/api/branches/${branchId}/ai`, { body: { block_id: selection.blockId, start: selection.start, end: selection.end, quote: selection.text, instruction: instr, demo_mode: provider === "demo" ? mode : "NORMAL", provider } }); load(r.id); }
    catch (e: any) { setErr(e.message); }
  };
  const act = async (name: string, after?: (r: any) => void) => {
    setErr("");
    try { const r = await api(`/api/ai/${req.id}/${name}`, { method: "POST" }); if (after) after(r); else await load(req.id); if (["accept", "undo"].includes(name)) onChanged(); }
    catch (e: any) { setErr(e.message); await load(req.id); }
  };

  return (
    <div>
      <p className="small">Select a sentence in a paragraph box, press Rewrite, then start the request. Proposals are never applied automatically.</p>
      {selection && <div className="box"><div className="label">Selected text</div>“{selection.text}”</div>}
      <label className="label">Instruction</label><textarea rows={2} aria-label="Instruction" value={instr} onChange={(e) => setInstr(e.target.value)} />
      {gemini && <><label className="label">AI service</label>
        <select aria-label="AI service" value={service} onChange={(e) => setService(e.target.value)}>
          <option value="demo">Demo (prepared replies, stays on this computer)</option>
          <option value="gemini">Google Gemini (sends the selected text to Google)</option></select></>}
      {provider === "demo" && <><label className="label">Demo behaviour (prepared replies, no model or keys)</label>
        <select aria-label="Demo behaviour" value={mode} onChange={(e) => setMode(e.target.value)}>{MODES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></>}
      <div className="row"><button disabled={!selection || !canEdit} onClick={start}>Ask AI to rewrite</button></div>
      {err && <div className="banner danger small">{err}</div>}

      {caseInfo?.context && (
        <details><summary className="small">Case instructions sent as context ({caseInfo.context.length})</summary>
          {caseInfo.context.map((c: any) => <div key={c.id} className="small">• {c.text} <i>({c.source})</i></div>)}</details>)}

      {past.length > 1 && (
        <details><summary className="small">Earlier requests on this draft ({past.length})</summary>
          {past.map((p) => <div key={p.id}><button className="link small" onClick={() => load(p.id)}>{p.by}, {fmtTime(p.created_at)}: {STATE_LABEL[p.state]}{p.outcome ? ` (${p.outcome})` : ""}</button></div>)}</details>)}

      {req && (
        <div className="box" ref={card}>
          <div className="row between"><b>{STATE_LABEL[req.state]}{req.outcome ? ` (${req.outcome})` : ""}</b><span className="small">attempt {req.attempt}</span></div>
          <div className="progress"><div style={{ width: req.progress + "%" }} /></div>
          {req.message && <div className="banner warn small">{req.message}</div>}
          <div className="small">Input revision <code>{req.input_revision_id.slice(0, 12)}</code>, sources: {req.context.map((c: any) => c.source.split(" ")[0]).join(", ") || "none"}</div>
          {req.held_replies > 0 && <div className="banner small">Demo: a reply is on its way but held. <button className="ghost small" onClick={() => api(`/api/ai/${req.id}/demo-deliver`, { method: "POST" }).then(() => load(req.id))}>Deliver it now</button></div>}
          {req.proposal && (
            <>
              <div className="cols">
                <div><div className="label">Old text</div><div className="box del">{req.selection}</div></div>
                <div><div className="label">Proposed text</div><div className="box ins">{req.proposal.text}</div></div>
              </div>
              {req.proposal.state === "pending" && !req.proposal.can_apply && <div className="banner danger small">{req.proposal.check_message || "This proposal cannot be applied."}</div>}
              {req.state === "waiting_for_review" && canEdit && (
                <div className="row">
                  <button disabled={!req.proposal.can_apply} onClick={() => act("accept")}>Accept</button>
                  <button className="ghost" onClick={() => act("reject")}>Reject</button>
                  {(req.proposal.check_code === "stale" || req.proposal.check_code === "context_changed") && <button onClick={() => act("rerun", (r) => load(r.id))}>Fresh proposal on current text</button>}
                </div>)}
              {req.proposal.state === "undone" && <div className="row"><span className="chip">Undone - the earlier wording is back</span></div>}
              {req.outcome === "accepted" && req.proposal.state !== "undone" && <div className="row"><span className="chip">Accepted - saved as a normal revision</span><button className="ghost" onClick={() => act("undo")}>Undo</button></div>}
            </>
          )}
          {req.outcome === "stale" && <div className="row"><button onClick={() => act("rerun", (r) => load(r.id))}>Fresh proposal on current text</button></div>}
          <div className="row">
            {["queued", "running", "waiting_for_review"].includes(req.state) && <button className="ghost" onClick={() => act("cancel")}>Cancel</button>}
            {["failed", "cancelled"].includes(req.state) && <button onClick={() => act("retry")}>Retry</button>}
          </div>
          <div className="row"><input placeholder="Feedback on this suggestion (optional)" aria-label="Feedback on this suggestion" value={fb} onChange={(e) => setFb(e.target.value)} />
            <button className="ghost small" onClick={() => api(`/api/ai/${req.id}/feedback`, { body: { text: fb } }).then(() => setFb(""))}>Send</button></div>
          <details><summary className="small">What happened ({req.events.length})</summary>{req.events.map((e: any, i: number) => <div className="small" key={i}>• {e.event}</div>)}</details>
        </div>
      )}
    </div>
  );
}
