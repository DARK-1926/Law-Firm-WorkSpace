"use client";
import { useEffect, useRef, useState } from "react";
import { api, download, fmtTime, fromEdit, toEdit } from "../lib/api";
import Icon from "../lib/icons";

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
  const seenPreview = useRef("");   // only reset the unsaved choices when a NEW preview arrives, not on every 4s refresh

  const load = async () => {
    try { const d = await api(`/api/reviews/${reviewId}`); setR(d); if (d.preview_withdrawn) { setNote(""); setRes({}); seenPreview.current = ""; } if (d.preview) { const k = (d.preview.id || "") + d.preview.merged_hash; if (k !== seenPreview.current) { seenPreview.current = k; setRes(Object.fromEntries(Object.entries<any>(d.preview.resolutions || {}).map(([k, v]) => [k, v.text ? { ...v, text: toEdit(v.text) } : v]))); } } }
    catch (e: any) { setErr(e.message); if (e.code === "access_revoked" || e.code === "not_found") setR(null); }
  };
  useEffect(() => { load(); const t = setInterval(load, 4000); return () => clearInterval(t); /* eslint-disable-next-line */ }, [reviewId]);
  const run = async (fn: () => Promise<any>) => { setErr(""); setNote(""); try { await fn(); } catch (e: any) { setErr(e.message); } await load(); };

  if (!r) return <div className="page">{err ? <div className="banner danger" role="alert">{err}</div> : <p className="empty">Loading…</p>}</div>;
  const canEdit = r.my_role === "partner" || r.my_role === "editor";
  const isPartner = r.my_role === "partner";
  const pv = r.preview;
  const key = () => crypto.randomUUID();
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
      <a href="#/" onClick={(e) => { e.preventDefault(); go(`#/case/${r.case_id}/reviews`); }}><Icon name="back" />Case</a>
      <h2>{r.title}</h2>
      <div className="steps">{FLOW.map((s) => <span key={s} className={"step" + (s === r.state ? " on" : "")} aria-current={s === r.state ? "step" : undefined}>{s === r.state ? "Now: " : ""}{s}</span>)}</div>
      <p className="small">Merging <b>{r.source_branch.name}</b> into <b>{r.target_branch.name}</b>, requested by {r.created_by}</p>
      {err && <div className="banner danger" role="alert">{err}</div>}
      {note && <div className="banner" role="status">{note}</div>}

      <div className="row">
        {r.state === "Approved" && canEdit && <button onClick={() => run(async () => { const m = await api(`/api/reviews/${reviewId}/merge`, { method: "POST", headers: { "Idempotency-Key": key() } }); setNote("Merged."); })}>Merge now</button>}
        {canEdit && ["Draft", "Changes Requested"].includes(r.state) && <button onClick={() => run(() => api(`/api/reviews/${reviewId}/submit`, { method: "POST" }))}>Submit for review</button>}
        {canEdit && r.state !== "Merged" && <button className={r.state === "Approved" ? "ghost" : ""} onClick={() => run(async () => { await api(`/api/reviews/${reviewId}/preview`, { body: { resolutions: resolutions() } }); setNote("A fresh preview was generated from the current saved versions. Earlier approvals no longer apply."); })}>{pv ? "Generate fresh preview" : "Prepare merge preview"}</button>}
        {r.state === "Merged" && <button onClick={() => download(`/api/reviews/${reviewId}/export`, "approved-version.docx")}>Export approved version (DOCX)</button>}
      </div>

      {r.preview_withdrawn && <div className="banner warn">A branch changed, or changes were requested, after the last preview. That preview and any approval of it no longer apply. Prepare a fresh preview.</div>}

      {pv && r.state !== "Merged" && (
        <div className="box">
          <h3>Merge preview</h3>
          <details className="more"><summary>Technical details</summary><div className="small meta"><span>Shared starting version: {pv.base_label}</span><span>target head <code>{pv.ours_rev.slice(0, 14)}</code></span><span>source head <code>{pv.theirs_rev.slice(0, 14)}</code></span><span>fingerprint <code>{pv.merged_hash.slice(0, 12)}</code></span></div></details>
          {pv.stale && <div className="banner danger">A branch changed after this preview was made. Generate a fresh preview - this one cannot be approved or merged.</div>}
          {pv.warnings.map((w: string, i: number) => <div key={i} className="banner warn small">{w}</div>)}
          {pv.conflicts.map((c: any) => {
            const x = res[c.block_id] || {};
            return (
              <div key={c.block_id} className="conflict">
                <b>Conflict: {c.kind.replace(/_/g, " ")}</b>
                <div className="cols">
                  <div><div className="label">{r.target_branch.name} (target){styleNote(c, c.ours)}</div><div className="box" dangerouslySetInnerHTML={{ __html: c.ours ? c.ours.markup : "<i>(deleted)</i>" }} /></div>
                  <div><div className="label">{r.source_branch.name} (source){styleNote(c, c.theirs)}</div><div className="box" dangerouslySetInnerHTML={{ __html: c.theirs ? c.theirs.markup : "<i>(deleted)</i>" }} /></div>
                </div>
                {c.open_comments && c.open_comments.length > 0 && (
                  <div className="banner warn small"><b>Open comments on this clause (recorded with your decision):</b>
                    {c.open_comments.map((o: any) => <div key={o.id}>{o.author} on <i>{o.branch}</i>: {o.body}{o.quote ? <> (about “{o.quote}”)</> : null}</div>)}</div>
                )}
                {c.base && <div className="small">Starting copy: <span dangerouslySetInnerHTML={{ __html: c.base.markup }} /></div>}
                {canEdit && (<>
                  <div className="row choices">
                    {["ours", "theirs", "custom"].map((ch) => <label key={ch}><input type="radio" name={"r" + c.block_id} checked={x.choice === ch} onChange={() => setRes({ ...res, [c.block_id]: { ...x, choice: ch } })} /> {ch === "ours" ? "Keep target's" : ch === "theirs" ? "Keep source's" : "Write my own"}</label>)}
                  </div>
                  {x.choice === "custom" && <textarea rows={2} placeholder="Final wording" value={x.text || ""} onChange={(e) => setRes({ ...res, [c.block_id]: { ...x, text: e.target.value } })} />}
                  <input placeholder="Reason for this choice (required)" aria-label="Reason for this choice (required)" value={x.reason || ""} onChange={(e) => setRes({ ...res, [c.block_id]: { ...x, reason: e.target.value } })} />
                </>)}
                <div className={pv.unresolved.includes(c.block_id) ? "small warnText" : "small"}>{pv.unresolved.includes(c.block_id) ? <><Icon name="alert" /> Not resolved yet</> : <><Icon name="check" /> Resolved: {pv.resolutions[c.block_id]?.reason || ""}</>}</div>
              </div>
            );
          })}
          {pv.conflicts.length > 0 && canEdit && <button onClick={() => run(async () => { await api(`/api/reviews/${reviewId}/preview`, { body: { resolutions: resolutions() } }); })}>Save my choices and refresh preview</button>}
          {pv.open_conflicts.length > 0 && (
            <div className="banner danger">A draft still has an unresolved editing conflict, so this cannot be approved. {pv.open_conflicts.map((o: any) => <a key={o.id} href={"#/branch/" + o.branch_id}>Resolve it on {o.branch} </a>)}</div>)}
          <h4>What merging changes in {r.target_branch.name}</h4>
          {pv.changes.length === 0 && <p className="small">Nothing: the combined text is the same as {r.target_branch.name}.</p>}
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
                <div>Starting copy: {html(c.base)}</div><div>{r.target_branch.name}: {html(c.ours)}</div><div>{r.source_branch.name}: {html(c.theirs)}</div>
                <div><b>Result: {html(c.result)}</b></div>
              </div>))}</div>}
          {pv.target_changes.length > 0 && (
            <details className="more"><summary>What {r.target_branch.name} already changed since the shared start ({pv.target_changes.length})</summary>
              {pv.target_changes.map((c: any) => (
                <div key={c.block_id} className={"change " + c.status}>
                  <span className={"chip kind-" + c.status}>{c.status === "removed" ? "Deleted" : c.status === "added" ? "Added" : c.status === "moved" ? "Moved" : "Changed"}</span> {c.status === "moved" ? <span>{c.after}</span> : c.diff.map((d: any, i: number) => <span key={i} className={"diff " + d.op}>{d.text}</span>)}
                </div>))}
            </details>)}
          <h4>Combined text that would be saved</h4>
          <div className="merged">{pv.blocks.map((b: any) => <div key={b.id} className={"sblock t-" + b.type + (pv.unresolved.includes(b.id) ? " hl" : "")} dangerouslySetInnerHTML={{ __html: b.markup }} />)}</div>
          {isPartner && !pv.stale && r.state === "In Review" && <div className="row"><button disabled={unsaved || pv.unresolved.length > 0 || pv.open_conflicts.length > 0} onClick={() => run(async () => { await api(`/api/reviews/${reviewId}/approve`, { body: { preview_id: pv.id }, headers: { "Idempotency-Key": key() } }); setNote("Approved: this approval is bound to these two saved versions and this exact combined text."); })}>Approve this exact preview (partner)</button>{unsaved && <span className="small warnText">You changed a choice. Save it and check the preview before approving.</span>}</div>}
          {!isPartner && <div className="small">Only a partner with current access to this case can approve.</div>}
        </div>
      )}

      {r.merge && <div className="banner">Merged into <b>{r.target_branch.name}</b>. Shared starting version: {r.merge.base_label}.<details className="more"><summary>Technical details</summary><div className="small">Saved as <code>{r.merge.revision_id.slice(0, 14)}</code></div></details></div>}
      {r.decisions.length > 0 && <div className="box"><h3>Conflicts and decisions</h3>
        {r.decisions.map((c: any) => (
          <div key={c.block_id} className="change small">
            <div>{r.target_branch.name}: <span dangerouslySetInnerHTML={{ __html: c.ours ?? "<i>(deleted)</i>" }} /></div>
            <div>{r.source_branch.name}: <span dangerouslySetInnerHTML={{ __html: c.theirs ?? "<i>(deleted)</i>" }} /></div>
            <div><b>Chosen: {c.choice === "ours" ? `${r.target_branch.name}'s wording` : c.choice === "theirs" ? `${r.source_branch.name}'s wording` : "new wording"}.</b> Reason: {c.reason}</div>
            {c.open_comments.map((o: any) => <div key={o.id} className="warnText">Open comment then, by {o.author}: {o.body}</div>)}
          </div>))}</div>}

      <h3>Approval history (kept forever)</h3>
      <div className="tablewrap"><table><thead><tr><th>Approver</th><th>Status</th><th>When</th></tr></thead>
        <tbody>{r.approvals.length === 0 && <tr><td colSpan={3} className="small">No approvals yet.</td></tr>}
          {r.approvals.map((a: any) => <tr key={a.id}><td>{a.approver}<details className="more"><summary>Technical details</summary><div className="small">Target <code>{a.target_rev.slice(0, 12)}</code>, source <code>{a.source_rev.slice(0, 12)}</code>, fingerprint <code>{a.merged_hash}</code></div></details></td>
            <td><span className={"chip st-" + a.status}>{a.status}</span>{a.reason ? <div className="small">{a.reason}</div> : null}</td><td>{fmtTime(a.created_at)}</td></tr>)}</tbody></table></div>

      <h3>Review discussion</h3>
      {r.state === "Merged" && r.comments.length === 0 && <p className="small">No review comments.</p>}
      {r.comments.map((c: any, i: number) => <div key={i} className="comment"><b>{c.author}</b> {c.kind === "changes" && <span className="chip st-superseded">requested changes</span>}<div>{c.body}</div><div className="small">{fmtTime(c.ts)}</div></div>)}
      {r.state !== "Merged" && <div className="row"><input placeholder="Comment on this review…" aria-label="Comment on this review" value={comment} onChange={(e) => setComment(e.target.value)} />
        <button className="ghost" onClick={() => comment && run(async () => { await api(`/api/reviews/${reviewId}/comments`, { body: { body: comment } }); setComment(""); })}>Comment</button>
        {(r.my_role === "partner" || r.my_role === "invited_reviewer") && <button className="ghost" onClick={() => (comment.trim() ? run(async () => { await api(`/api/reviews/${reviewId}/comments`, { body: { body: comment, kind: "changes" } }); setComment(""); }) : setErr("Write what needs to change in the box first."))}>Request changes</button>}</div>}
    </div>
  );
}
