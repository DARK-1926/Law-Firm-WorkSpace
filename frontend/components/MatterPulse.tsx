"use client";
import { useEffect, useState } from "react";
import { api, fmtTime } from "../lib/api";
import { CLIENT, PARTNER, splitRows, taskFor, who, type Step } from "../lib/pulse";

// What changed, which decisions it affects, and who must act. Only the official copy, only recorded facts.
export default function MatterPulse({ caseId, d, me, run, go }: { caseId: string; d: any; me: any; run: (fn: () => Promise<any>) => Promise<void>; go: (h: string) => void }) {
  const [p, setP] = useState<any>(null);
  const [err, setErr] = useState("");
  const load = () => api(`/api/cases/${caseId}/pulse`).then((x) => { setP(x); setErr(""); }).catch((e: any) => setErr(e.message));
  useEffect(() => { load(); /* eslint-disable-next-line */ }, [caseId, d]);          // d is fetched again every few seconds

  if (!p) return err ? <div className="banner danger">{err}</div> : <p className="small">Loading…</p>;
  const { open, settled } = splitRows<any>(p.rows, me.id);
  const team = d.team.filter((m: any) => m.active).map((m: any) => m.user_id);
  const has = (t: { title: string; assignee_id: string }) => d.tasks.some((x: any) => !x.done && x.title === t.title && x.assignee_id === t.assignee_id);
  const open_ = (r: any) => go(`#/branch/${r.branch_id}?block=${r.block_id}&story=1`);

  const card = (r: any) => {
    const c = r.client, a = r.partner;
    const old = [c.state === "reopened" && c.confirmed_wording, a.state === "reopened" && a.approved_wording].find(Boolean);
    const canApprove = r.wording !== null && r.next.some((s: Step) => s.action === "approve" && s.who_id === me.id);
    return (
      <div key={r.document_id + r.block_id} className="box pulseRow">
        {/* what to do comes first: it is the reason to look at the card */}
        {r.next.map((s: Step, i: number) => {
          const t = taskFor(r, s, team);
          return <div key={i} className="row pulseStep">
            <b>{who(s, me.id, r.wording === null)}</b>
            {t && (has(t) ? <span className="chip ok">task added</span>
              : <button className="ghost small" onClick={() => run(async () => { await api(`/api/cases/${caseId}/tasks`, { body: { ...t, branch_id: r.branch_id } }); })}>Make a task</button>)}
          </div>;
        })}
        <div className="small">{r.document}</div>
        {old ? <><div className="small">Was</div><blockquote className="wording was">{old}</blockquote><div className="small">Now</div></> : null}
        <blockquote className="wording">{r.wording ?? "This paragraph is not in the official copy."}</blockquote>
        {c.state === "not_in_official" && c.confirmed_wording && <><div className="small">The client confirmed</div><blockquote className="wording">{c.confirmed_wording}</blockquote></>}
        <div className="pulseStates">
          <div><span className="small">Client</span> <span className={"chip " + CLIENT[c.state][1]}>{CLIENT[c.state][0]}</span></div>
          <div><span className="small">Partner</span> <span className={"chip " + PARTNER[a.state][1]}>{PARTNER[a.state][0]}</span></div>
        </div>
        {c.note && <div className="small">Client's note: {c.note}</div>}
        {r.differs.map((x: any, i: number) => <div key={i} className="banner warn">Client instruction asks for <b>{x.asked}</b>; this says <b>{x.found.map((f: any) => f.value).join(", ")}</b>.{c.state === "confirmed" && " If the client agreed to this, update it under Client instructions."}</div>)}
        <div className="row">
          {canApprove && <button className="small" onClick={() => confirm("Approve this wording as partner?\n\n" + r.wording) && run(async () => { await api(`/api/branches/${r.branch_id}/blocks/${r.block_id}/approve`, { body: { wording: r.wording } }); await load(); })}>Approve this wording</button>}
          {r.wording !== null && <button className="ghost small" onClick={() => open_(r)}>Open the clause</button>}
        </div>
        {(c.question || a.by) && <details><summary className="small">Who and when</summary>
          {c.question && <div className="small">Asked: {c.question}</div>}
          {c.by && c.at && <div className="small">Client: {c.by} · {fmtTime(c.at)}</div>}
          {a.by && <div className="small">Partner: {a.by} · {fmtTime(a.at)}</div>}
        </details>}
      </div>
    );
  };

  return (
    <div>
      {err && <div className="banner danger">{err}</div>}
      <p className="small">Paragraphs of the official copy that the client was asked about, a partner approved, or that go against the client's instructions.</p>
      {p.rows.length === 0 && <p className="empty">Nothing here yet. Open a draft, click a paragraph, then press “Ask client”.</p>}
      {open.length > 0 && <><h4>To do ({open.length})</h4>{open.map(card)}</>}
      {settled.length > 0 && <><h4>Still settled ({settled.length})</h4>{settled.map(card)}</>}
    </div>
  );
}
