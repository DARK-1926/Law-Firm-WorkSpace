"use client";
import { useEffect, useRef, useState } from "react";
import { api, fmtTime } from "../lib/api";

export type Compose = { blockId: string; start?: number; end?: number; quote: string };

const WHERE: Record<string, string> = { attached: "on this paragraph", changed: "text changed since, check it", unresolved: "paragraph not in this copy" };

// Comments on a document: firm-only or shared, with replies and the option to tell one person.
export default function Comments({ branchId, info, team, me, composeFor, setComposeFor, reload, setErr, goToBlock }: {
  branchId: string; info: any; team: any[]; me: any; composeFor: Compose | null; setComposeFor: (c: Compose | null) => void;
  reload: () => void; setErr: (s: string) => void; goToBlock: (id: string) => void;
}) {
  const [text, setText] = useState("");
  const [firmOnly, setFirmOnly] = useState(true);
  const [tell, setTell] = useState("");
  const [replyTo, setReplyTo] = useState("");
  const [reply, setReply] = useState("");
  const [replyTell, setReplyTell] = useState("");
  useEffect(() => { setFirmOnly(true); setTell(""); }, [composeFor?.blockId, composeFor?.start]);

  const inFirm = !!info && info.role !== "invited_reviewer";
  // nobody can be told about a comment they are not allowed to see
  const canSee = (internal: boolean) => team.filter((m) => m.active && m.user_id !== me.id && !(internal && m.role === "invited_reviewer"));
  const picker = (internal: boolean, value: string, set: (v: string) => void) => (
    <select aria-label="Tell someone" value={canSee(internal).some((m) => m.user_id === value) ? value : ""} onChange={(e) => set(e.target.value)}>
      <option value="">Tell someone (optional)</option>
      {canSee(internal).map((m) => <option key={m.user_id} value={m.user_id}>{m.name}{m.role === "invited_reviewer" ? " (outside reviewer)" : ""}</option>)}
    </select>
  );
  const named = (internal: boolean, id: string) => (canSee(internal).some((m) => m.user_id === id) ? [id] : []);
  const acting = useRef(false);          // a double click must not post the same words twice
  const attempt = async (fn: () => Promise<any>) => {
    if (acting.current) return;
    acting.current = true;
    try { await fn(); setErr(""); reload(); } catch (e: any) { setErr(e.message); }
    acting.current = false;
  };

  const add = () => composeFor && text.trim() && attempt(async () => {
    const internal = inFirm && firmOnly;
    await api(`/api/branches/${branchId}/comments`, { body: { block_id: composeFor.blockId, body: text, start: composeFor.start, end: composeFor.end,
      quote: composeFor.start === undefined ? undefined : composeFor.quote, internal: inFirm ? firmOnly : undefined, mentions: named(internal, tell) } });
    setComposeFor(null); setText("");
  });
  const send = (c: any) => reply.trim() && attempt(async () => {
    await api(`/api/comments/${c.id}/replies`, { body: { body: reply, mentions: named(c.internal, replyTell) } });
    setReply(""); setReplyTo(""); setReplyTell("");
  });

  const list = info?.comments || [];
  return (
    <div>
      {composeFor && (
        <div className="box compose"><div className="small">Comment on:</div><div className="quote">“{composeFor.quote}”</div>
          <textarea rows={3} aria-label="Your comment" value={text} onChange={(e) => setText(e.target.value)} placeholder="Write your comment…" />
          <div className="row">
            {picker(inFirm && firmOnly, tell, setTell)}
            {inFirm && <label className="check"><input type="checkbox" checked={firmOnly} onChange={(e) => setFirmOnly(e.target.checked)} /> Firm only</label>}
          </div>
          {inFirm && <div className="small">{firmOnly ? "Outside reviewers will not see this." : "Outside reviewers invited to this case will see this."}</div>}
          <div className="row"><button disabled={!text.trim()} onClick={add}>Add comment</button><button className="ghost" onClick={() => { setComposeFor(null); setText(""); }}>Cancel</button></div></div>)}
      {list.length === 0 && <p className="empty">No comments yet. Press Comment on a paragraph (select words first to comment on just those).</p>}
      {list.map((c: any) => (
        <div key={c.id} className={"comment " + c.state}>
          <div><b>{c.author}</b> <span className="small meta"><span>{fmtTime(c.created_at)}</span>{inFirm && <span className={"chip " + (c.internal ? "firm" : "shared")}>{c.internal ? "Firm only" : "Reviewer can see"}</span>}</span></div>
          <div className="quote">“{c.quote}”</div>
          <div>{c.body}</div>
          {c.replies.map((r: any) => <div key={r.id} className="reply"><b>{r.author}</b> <span className="small">{fmtTime(r.created_at)}</span><div>{r.body}</div></div>)}
          <div className="row small">
            <span className={"chip loc-" + c.location}>{WHERE[c.location] || c.location}</span>
            {c.state !== "open" && <span className="chip">{c.state}</span>}
            {c.location !== "unresolved" && <button className="link" onClick={() => goToBlock(c.block_id)}>Show</button>}
            <button className="ghost small" onClick={() => { setReplyTo(replyTo === c.id ? "" : c.id); setReply(""); setReplyTell(""); }}>Reply</button>
            <button className="ghost small" onClick={() => attempt(() => api(`/api/comments/${c.id}/${c.state === "open" ? "resolved" : "open"}`, { method: "POST" }))}>{c.state === "open" ? "Resolve" : "Reopen"}</button>
          </div>
          {replyTo === c.id && (
            <div className="box compose">
              <textarea rows={2} aria-label="Your reply" autoFocus value={reply} onChange={(e) => setReply(e.target.value)} placeholder="Write your reply…" />
              <div className="row">{picker(c.internal, replyTell, setReplyTell)}<span className="grow" /><button disabled={!reply.trim()} onClick={() => send(c)}>Send reply</button></div>
            </div>)}
          {c.location_note && <div className="small warnText">{c.location_note}</div>}
        </div>
      ))}
    </div>
  );
}
