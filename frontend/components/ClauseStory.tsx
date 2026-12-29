"use client";
import { useEffect, useState } from "react";
import { api, fmtTime } from "../lib/api";
import { draftName, snippet } from "../lib/names";

const DID: Record<string, string> = {
  imported: "brought it in", edited: "changed it", ai: "used AI on it", restored: "restored older text",
  conflict_resolved: "settled an editing conflict", approved: "approved the change",
  client_asked: "asked the client", client_answered: "answered",
};
const ANSWER: Record<string, string> = {
  yes: "Confirmed this wording", no: "Did not confirm it", clarify: "Asked for clarification",
};

// The story of one paragraph: who changed it, why, and who approved it. Only recorded facts are shown.
export default function ClauseStory({ branchId, blockId, tick, onClose }: { branchId: string; blockId: string; tick: unknown; onClose: () => void }) {
  const [story, setStory] = useState<any>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    let stale = false;              // a slow answer for a paragraph we have left must not be shown
    setErr("");
    api(`/api/branches/${branchId}/blocks/${blockId}/story`)
      .then((s) => { if (!stale) setStory(s); })
      .catch((e: any) => { if (!stale) setErr(e.message); });
    return () => { stale = true; };
  }, [branchId, blockId, tick]);

  const s = story?.block_id === blockId ? story : null;
  return (
    <div>
      <div className="row between"><b>History of this paragraph</b><button className="ghost small" onClick={onClose}>Show all history</button></div>
      {err && <div className="banner danger">{err}</div>}
      {!s && !err && <p className="small">Loading…</p>}
      {s && (
        <>
          <p className="small">{s.text === null ? "This paragraph is no longer in this copy." : "“" + snippet(s.text) + "”"}</p>
          {s.entries.length === 0 && <p className="small">Nothing recorded yet. New changes appear after they are saved.</p>}
          {s.entries.map((e: any, i: number) => e.kind.startsWith("client_") ? (
            <div key={i} className="box">
              <div><b>{e.by}</b> {DID[e.kind]}</div>
              <div className="small">{fmtTime(e.at)}</div>
              <blockquote className="wording">{e.after}</blockquote>
              <div className="small">{e.reason.map((r: string, j: number) => (e.kind === "client_answered" && j === 0 ? ANSWER[r] || r : r)).join(" · ")}</div>
            </div>
          ) : (
            <div key={i} className="box">
              <div><b>{e.by}</b> {DID[e.kind] || "changed it"}</div>
              <div className="small">{draftName(e.copy)} · {fmtTime(e.at)} {e.direct && <span className="chip unk">without partner approval</span>}</div>
              {e.review && <div className="small">Asked by {e.review.asked_by} · approved by {e.review.approved_by} · applied by {e.review.applied_by}. <a href={"#/review/" + e.review.id}>Open the review</a></div>}
              {e.kind === "approved" && e.before === e.after && <div className="small">The wording of this copy was kept.</div>}
              {e.kind === "imported" && <div className="change">{e.after}</div>}
              {e.kind !== "imported" && e.before !== e.after && <div className="change">{e.diff.map((d: any, j: number) => <span key={j} className={"diff " + d.op}>{d.text}</span>)}</div>}
              {e.after === null && <div className="small">The paragraph was removed.</div>}
              {e.before !== null && e.before === e.after && e.kind !== "approved" && <div className="small">Only the formatting changed.</div>}
              {e.kind !== "imported" && <div className="small"><b>Why:</b> {e.reason.length ? e.reason.join(" · ") : "No reason recorded."}</div>}
            </div>
          ))}
          <h4>Said about this paragraph</h4>
          {s.comments.length === 0 && <p className="small">No comments.</p>}
          {s.comments.map((c: any) => (
            <div key={c.id} className="box">
              <div><b>{c.author}</b> {c.internal && <span className="chip">firm only</span>} {c.state === "resolved" && <span className="chip ok">resolved</span>}</div>
              <div>{c.body}</div>
              {c.replies.map((r: any) => <div key={r.id} className="small">↳ <b>{r.author}</b>: {r.body}</div>)}
            </div>
          ))}
        </>
      )}
    </div>
  );
}
