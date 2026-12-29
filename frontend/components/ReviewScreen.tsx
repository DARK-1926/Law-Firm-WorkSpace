"use client";
import { useEffect, useRef, useState } from "react";
import { api, download, fmtTime, fromEdit, toEdit } from "../lib/api";
import Icon from "../lib/icons";
import { draftName, stateName } from "../lib/names";
import InstructionCheck from "./InstructionCheck";

const FLOW = ["Draft", "In Review", "Changes Requested", "Approved", "Merged"];

const STYLE: Record<string, string> = { paragraph: "Paragraph", title: "Title", heading: "Heading", bullet: "Bulleted list", number: "Numbered list" };
const styleOf = (b: any) => (STYLE[b.type] || b.type) + (b.type === "heading" ? ` ${b.level || 2}` : "");
// shown only when the two sides differ in style, where the words alone would look the same
const styleNote = (c: any, side: any) => (side && c.ours && c.theirs && styleOf(c.ours) !== styleOf(c.theirs) ? ` - style: ${styleOf(side)}` : "");

export default function ReviewScreen({ reviewId, me, go }: { reviewId: string; me: any; go: (h: string) => void }) {
  const [r, setR] = useState<any>(null);
  const [res, setRes] = useState<Record<string, any>>({});
  const [err, setErr] = useState("");
  const [note, setNote] = useState("");
  const [comment, setComment] = useState("");
  const [firmOnly, setFirmOnly] = useState(true);
  const [moved, setMoved] = useState(false);       // the preview changed under the reader's eyes
  const acting = useRef(false);                     // my own action is running: no second click
  const myPreview = useRef("");                     // the preview I asked for myself needs no warning
  const everPreview = useRef(false);
  const seenPreview = useRef("");   // only reset the unsaved choices when a NEW preview arrives, not on every 4s refresh

  const load = async () => {
    try { const d = await api(`/api/reviews/${reviewId}`); setR(d); if (d.preview_withdrawn) { setNote(""); setRes({}); seenPreview.current = ""; } if (d.preview) { const k = (d.preview.id || "") + d.preview.merged_hash; if (k !== seenPreview.current) { if (everPreview.current && d.preview.id !== myPreview.current) setMoved(true); everPreview.current = true; seenPreview.current = k; setRes(Object.fromEntries(Object.entries<any>(d.preview.resolutions || {}).map(([k, v]) => [k, v.text ? { ...v, text: toEdit(v.text) } : v]))); } } }
    catch (e: any) { setErr(e.message); if (e.code === "access_revoked" || e.code === "not_found") setR(null); }
  };
  useEffect(() => { load(); const t = setInterval(load, 4000); return () => clearInterval(t); /* eslint-disable-next-line */ }, [reviewId]);
  const run = async (fn: () => Promise<any>) => {
    if (acting.current) return;
    acting.current = true; setErr(""); setNote("");
    try { await fn(); } catch (e: any) { setErr(e.message); }
    await load(); acting.current = false;
  };

  if (!r) return <div className="page">{err ? <div className="banner danger" role="alert">{err}</div> : <p className="empty">Loading…</p>}</div>;
  const canEdit = r.my_role === "partner" || r.my_role === "editor";
  const isPartner = r.my_role === "partner";
  const pv = r.preview;
  const key = () => crypto.randomUUID();
  const source = draftName(r.source_branch.name), target = draftName(r.target_branch.name);
  const savePreview = async () => { const p = await api(`/api/reviews/${reviewId}/preview`, { body: { resolutions: resolutions() } }); myPreview.current = p.id; };
  const makePreview = async () => { setMoved(false); await savePreview(); };
  const approve = async () => { await api(`/api/reviews/${reviewId}/approve`, { body: { preview_id: pv.id }, headers: { "Idempotency-Key": key() } }); };
  const apply = async () => { await api(`/api/reviews/${reviewId}/merge`, { method: "POST", headers: { "Idempotency-Key": key() } }); setNote(`Done: the ${target.toLowerCase()} now has these changes.`); };
  const post = (kind?: string) => run(async () => { await api(`/api/reviews/${reviewId}/comments`, { body: { body: comment, kind, internal: canEdit ? firmOnly : undefined } }); setComment(""); });
  // choices typed on screen but not yet saved into the preview that an approval would bind to
  const unsaved = !!pv && pv.conflicts.some((c: any) => {
    const x = res[c.block_id] || {}, y = pv.resolutions[c.block_id] || {};
    return (x.choice || "") !== (y.choice || "") || (x.reason || "") !== (y.reason || "") || (x.choice === "custom" && (x.text || "") !== toEdit(y.text || ""));
  });
  // the boxes hold what the lawyer typed; the server gets the same words as safe markup
  const resolutions = () => Object.fromEntries(Object.entries<any>(res).map(([k, v]) => [k, v.text ? { ...v, text: fromEdit(v.text) } : v]));
  const html = (m: string | null | undefined, gone = "(not in this draft)") => <span dangerouslySetInnerHTML={{ __html: m ?? `<i>${gone}</i>` }} />;

  return (
    <div className="page wide">
      <a href="#/" onClick={(e) => { e.preventDefault(); go(`#/case/${r.case_id}/home`); }}><Icon name="back" />Case home</a>
      <h2>{r.title}</h2>
      <div className="steps">{FLOW.map((s) => <span key={s} className={"step" + (s === r.state ? " on" : "")} aria-current={s === r.state ? "step" : undefined}>{s === r.state ? "Now: " : ""}{stateName(s)}</span>)}</div>
      <p className="small">{r.document_title ? r.document_title + ": " : ""}changes from <a href={"#/branch/" + r.source_branch.id}><b>{source}</b></a> into the <a href={"#/branch/" + r.target_branch.id}><b>{target}</b></a>, asked by {r.created_by}</p>
      {err && <div className="banner danger" role="alert">{err}</div>}
      {note && <div className="banner" role="status">{note}</div>}

      <div className="row">
        {r.state === "Approved" && canEdit && <button onClick={() => run(apply)}>Apply to the {target.toLowerCase()}</button>}
        {canEdit && ["Draft", "Changes Requested"].includes(r.state) && <button onClick={() => run(async () => { await api(`/api/reviews/${reviewId}/submit`, { method: "POST" }); await makePreview(); })}>Send for partner approval</button>}
        {canEdit && r.state !== "Merged" && <button className={r.state === "In Review" && !pv ? "" : "ghost"} onClick={() => run(async () => { const had = r.approvals.some((a: any) => a.status === "valid"); await makePreview(); setNote("Preview made from the latest saved text." + (had ? " Earlier approvals no longer apply." : "")); })}>{pv ? "Refresh preview" : "Prepare merge preview"}</button>}
        {r.state === "Merged" && <button onClick={() => download(`/api/reviews/${reviewId}/export`, "approved-version.docx")}>Export approved version (DOCX)</button>}
      </div>

      {r.preview_withdrawn && <div className="banner warn">The text changed, or changes were asked for, after the last preview. That preview and any approval of it no longer count. Prepare a new one.</div>}

      {pv && r.state !== "Merged" && (
        <div className="box">
          <h3>Merge preview</h3>
          <details className="more"><summary>Technical details</summary><div className="small meta"><span>Shared starting version: {pv.base_label}</span><span>target head <code>{pv.ours_rev.slice(0, 14)}</code></span><span>source head <code>{pv.theirs_rev.slice(0, 14)}</code></span><span>fingerprint <code>{pv.merged_hash.slice(0, 12)}</code></span></div></details>
          {pv.stale && <div className="banner danger">The text changed after this preview was made. Refresh it: this one cannot be approved or applied.</div>}
          {pv.warnings.map((w: string, i: number) => <div key={i} className="banner warn small">{w}</div>)}
          {pv.conflicts.map((c: any) => {
            const x = res[c.block_id] || {};
            return (
              <div key={c.block_id} className="conflict">
                <b>Conflict: {c.kind.replace(/_/g, " ")}</b>
                <div className="cols">
                  <div><div className="label">{target}{styleNote(c, c.ours)}</div><div className="box" dangerouslySetInnerHTML={{ __html: c.ours ? c.ours.markup : "<i>(deleted)</i>" }} /></div>
                  <div><div className="label">{source}{styleNote(c, c.theirs)}</div><div className="box" dangerouslySetInnerHTML={{ __html: c.theirs ? c.theirs.markup : "<i>(deleted)</i>" }} /></div>
                </div>
                {c.open_comments && c.open_comments.length > 0 && (
                  <div className="banner warn small"><b>Open comments on this clause (recorded with your decision):</b>
                    {c.open_comments.map((o: any) => <div key={o.id}>{o.author} on <i>{o.branch}</i>: {o.body}{o.quote ? <> (about “{o.quote}”)</> : null}</div>)}</div>
                )}
                {c.base && <div className="small">Starting copy: <span dangerouslySetInnerHTML={{ __html: c.base.markup }} /></div>}
                {canEdit && (<>
                  <div className="row choices">
                    {["ours", "theirs", "custom"].map((ch) => <label key={ch}><input type="radio" name={"r" + c.block_id} checked={x.choice === ch} onChange={() => setRes({ ...res, [c.block_id]: { ...x, choice: ch } })} /> {ch === "ours" ? `Keep ${target}` : ch === "theirs" ? `Keep ${source}` : "Write my own"}</label>)}
                  </div>
                  {x.choice === "custom" && <textarea rows={2} placeholder="Final wording" value={x.text || ""} onChange={(e) => setRes({ ...res, [c.block_id]: { ...x, text: e.target.value } })} />}
                  <input placeholder="Reason for this choice (required)" aria-label="Reason for this choice (required)" value={x.reason || ""} onChange={(e) => setRes({ ...res, [c.block_id]: { ...x, reason: e.target.value } })} />
                </>)}
                <div className={pv.unresolved.includes(c.block_id) ? "small warnText" : "small"}>{pv.unresolved.includes(c.block_id) ? <><Icon name="alert" /> Not resolved yet</> : <><Icon name="check" /> Resolved: {pv.resolutions[c.block_id]?.reason || ""}</>}</div>
              </div>
            );
          })}
          {pv.conflicts.length > 0 && canEdit && <button onClick={() => run(savePreview)}>Save my choices and refresh preview</button>}
          {pv.open_conflicts.length > 0 && (
            <div className="banner danger">A draft still has an unresolved editing conflict, so this cannot be approved. {pv.open_conflicts.map((o: any) => <a key={o.id} href={"#/branch/" + o.branch_id}>Resolve it on {o.branch} </a>)}</div>)}
          <h4>What merging changes in the {target.toLowerCase()}</h4>
          {pv.changes.length === 0 && <p className="small">Nothing: the combined text is the same as the {target.toLowerCase()}.</p>}
          {pv.changes.map((c: any) => (
            <div key={c.block_id} className={"change " + c.status}>
              <span className={"chip kind-" + c.status}>{c.status === "removed" ? "Deleted" : c.status === "added" ? "Added" : c.status === "moved" ? "Moved" : c.moved ? "Changed and moved" : "Changed"}</span> {c.note ? <i>({c.note}) </i> : null}
              {c.status === "moved" ? <span>{c.after}</span> : c.diff.map((d: any, i: number) => <span key={i} className={"diff " + d.op}>{d.text}</span>)}
              {c.open_comments.map((o: any) => <div key={o.id} className="small warnText">Open comment by {o.author}: {o.body}</div>)}
            </div>
          ))}
          {pv.combined.length > 0 && <div className="banner warn"><b>Combined from both drafts. Neither lawyer wrote this exact sentence, so read it carefully.</b>
            {pv.combined.map((c: any) => (
              <div key={c.block_id} className="change small">
                <div>Starting copy: {html(c.base)}</div><div>{target}: {html(c.ours)}</div><div>{source}: {html(c.theirs)}</div>
                <div><b>Result: {html(c.result)}</b></div>
              </div>))}</div>}
          {moved && <div className="banner danger row between" role="alert"><span>The text to be approved has <b>just changed</b>. Read it again before you approve.</span>
            <button onClick={() => setMoved(false)}>I have read the new text</button></div>}
          <InstructionCheck items={pv.instruction_check} showOpen />
          {isPartner && !pv.stale && r.state === "In Review" && (
            <div className="row decide">
              <button disabled={moved || unsaved || pv.unresolved.length > 0 || pv.open_conflicts.length > 0} onClick={() => run(async () => { await approve(); await apply(); })}>Approve and apply</button>
              <button className="ghost" disabled={moved || unsaved || pv.unresolved.length > 0 || pv.open_conflicts.length > 0} onClick={() => run(async () => { await approve(); setNote("Approved. The approval holds only for exactly this text; apply it when you are ready."); })}>Approve only</button>
              {unsaved && <span className="small warnText">You changed a choice. Save it and check the preview before approving.</span>}
            </div>)}
          {!isPartner && r.state === "In Review" && <div className="small">Waiting for a partner of this case to approve.</div>}
          {pv.target_changes.length > 0 && (
            <details className="more"><summary>What the {target.toLowerCase()} already changed since this copy was made ({pv.target_changes.length})</summary>
              {pv.target_changes.map((c: any) => (
                <div key={c.block_id} className={"change " + c.status}>
                  <span className={"chip kind-" + c.status}>{c.status === "removed" ? "Deleted" : c.status === "added" ? "Added" : c.status === "moved" ? "Moved" : "Changed"}</span> {c.status === "moved" ? <span>{c.after}</span> : c.diff.map((d: any, i: number) => <span key={i} className={"diff " + d.op}>{d.text}</span>)}
                </div>))}
            </details>)}
          <h4>Combined text that would be saved</h4>
          <div className="merged">{pv.blocks.map((b: any) => <div key={b.id} className={"sblock t-" + b.type + (pv.unresolved.includes(b.id) ? " hl" : "")} dangerouslySetInnerHTML={{ __html: b.markup }} />)}</div>
        </div>
      )}

      {pv && r.state === "Merged" && pv.changes.length > 0 && <div className="box"><h3>What was changed</h3>
        {pv.changes.map((c: any) => <div key={c.block_id} className={"change " + c.status}><span className={"chip kind-" + c.status}>{c.status === "removed" ? "Deleted" : c.status === "added" ? "Added" : c.status === "moved" ? "Moved" : "Changed"}</span> {c.status === "moved" ? <span>{c.after}</span> : c.diff.map((d: any, i: number) => <span key={i} className={"diff " + d.op}>{d.text}</span>)}</div>)}</div>}

      {r.merge && <div className="banner">Applied to the <b>{target.toLowerCase()}</b>. Shared starting version: {r.merge.base_label}.<details className="more"><summary>Technical details</summary><div className="small">Saved as <code>{r.merge.revision_id.slice(0, 14)}</code></div></details></div>}
      {r.decisions.length > 0 && <div className="box"><h3>Conflicts and decisions</h3>
        {r.decisions.map((c: any) => (
          <div key={c.block_id} className="change small">
            <div>{target}: <span dangerouslySetInnerHTML={{ __html: c.ours ?? "<i>(deleted)</i>" }} /></div>
            <div>{source}: <span dangerouslySetInnerHTML={{ __html: c.theirs ?? "<i>(deleted)</i>" }} /></div>
            <div><b>Chosen: {c.choice === "ours" ? `${target} wording` : c.choice === "theirs" ? `${source} wording` : "new wording"}.</b> Reason: {c.reason}</div>
            {c.open_comments.map((o: any) => <div key={o.id} className="warnText">Open comment then, by {o.author}: {o.body}</div>)}
          </div>))}</div>}

      <h3>Approval history</h3>
      <div className="tablewrap"><table><thead><tr><th>Approver</th><th>Status</th><th>When</th></tr></thead>
        <tbody>{r.approvals.length === 0 && <tr><td colSpan={3} className="small">No approvals yet.</td></tr>}
          {r.approvals.map((a: any) => <tr key={a.id}><td>{a.approver}<details className="more"><summary>Technical details</summary><div className="small">Target <code>{a.target_rev.slice(0, 12)}</code>, source <code>{a.source_rev.slice(0, 12)}</code>, fingerprint <code>{a.merged_hash}</code></div></details></td>
            <td><span className={"chip st-" + a.status}>{a.status}</span>{a.reason ? <div className="small">{a.reason}</div> : null}</td><td>{fmtTime(a.created_at)}</td></tr>)}</tbody></table></div>

      <h3>Discussion</h3>
      {r.state === "Merged" && r.comments.length === 0 && <p className="small">No review comments.</p>}
      {r.comments.map((c: any, i: number) => <div key={i} className="comment"><b>{c.author}</b> {c.kind === "changes" && <span className="chip st-superseded">requested changes</span>} {canEdit && <span className={"chip " + (c.internal ? "firm" : "shared")}>{c.internal ? "Firm only" : "Reviewer can see"}</span>}<div>{c.body}</div><div className="small">{fmtTime(c.ts)}</div></div>)}
      {r.state !== "Merged" && <div className="row"><input className="grow" placeholder="Comment on this review…" aria-label="Comment on this review" value={comment} onChange={(e) => setComment(e.target.value)} />
        {canEdit && <label className="check"><input type="checkbox" checked={firmOnly} onChange={(e) => setFirmOnly(e.target.checked)} /> Firm only</label>}
        <button className="ghost" onClick={() => comment.trim() && post()}>Comment</button>
        {(r.my_role === "partner" || r.my_role === "invited_reviewer") && <button className="ghost" onClick={() => (comment.trim() ? post("changes") : setErr("Write what needs to change in the box first."))}>Request changes</button>}</div>}
    </div>
  );
}
