"use client";
import { useEffect, useState } from "react";
import { api, plain } from "../lib/api";

export default function ReviewTable({ caseId, role, files, go }: { caseId: string; role: string; files: any[]; go: (h: string) => void }) {
  const [rows, setRows] = useState<any[]>([]);
  const [open, setOpen] = useState<any>(null);       // {entry, block}
  const [err, setErr] = useState("");
  const [corr, setCorr] = useState<Record<string, { value: string; note: string }>>({});
  const [refs, setRefs] = useState<any>(null);

  const load = async () => { try { setRows(await api(`/api/cases/${caseId}/review-table`)); } catch (e: any) { setErr(e.message); } };
  useEffect(() => { load(); /* eslint-disable-next-line */ }, [caseId]);
  const canEdit = role !== "invited_reviewer";
  // bring the highlighted sentence into view when a source is opened
  useEffect(() => { document.querySelector("#rt-source mark")?.scrollIntoView({ block: "center", behavior: "smooth" }); }, [open]);

  const openSource = async (e: any) => {
    try {
      const t = await api(`/api/file-versions/${e.version_id}/text`);
      setOpen({ entry: e, text: t });
    } catch (x: any) { setErr(x.message); }
  };

  return (
    <div>
      <p className="small">Values are found in each source version by code (no model needed). A lawyer's correction is shown separately and is <b>not</b> partner approval. “Unknown” never means 0 days.</p>
      {err && <div className="banner danger" role="alert">{err}</div>}
      <table className="rt"><thead><tr><th>Detail</th><th>Values found and where they came from</th><th>Review status</th></tr></thead><tbody>
        {rows.map((r) => (
          <tr key={r.kind}>
            <td><b>{r.label}</b></td>
            <td>
              {r.entries.map((e: any, i: number) => (
                <div key={i} className={"entry " + e.source}>
                  <b>{e.value ?? (e.label === "not_agreed" ? "No value agreed" : "-")}</b>{" "}
                  <span className="chip">{e.source === "document" ? (e.label === "not_agreed" ? "not agreed" : e.label) : e.label}</span>
                  {e.badge && <span className="chip badge">{e.badge}</span>}
                  <div className="small">Supplied by: {e.supplied_by}{e.source === "correction" && e.note ? " - " + e.note : ""}{e.source === "document" && !e.current && !e.badge ? "" : ""}</div>
                  {e.source === "document" && e.available && <a href="#" className="small" onClick={(ev) => { ev.preventDefault(); openSource(e); }} title={`${e.file_name} v${e.version_no}`}>Open the sentence</a>}
                </div>))}
              {r.missing_in.map((m: string) => <div key={m} className="small">No {r.label.toLowerCase()} found in {m}.</div>)}
              {canEdit && (
                <div className="row small">
                  <input placeholder={"Correct " + r.label.toLowerCase() + "…"} value={corr[r.kind]?.value || ""} onChange={(e) => setCorr({ ...corr, [r.kind]: { ...corr[r.kind], value: e.target.value, note: corr[r.kind]?.note || "" } })} />
                  <input placeholder="why" value={corr[r.kind]?.note || ""} onChange={(e) => setCorr({ ...corr, [r.kind]: { value: corr[r.kind]?.value || "", note: e.target.value } })} />
                  <button className="ghost small" onClick={async () => { try { await api(`/api/cases/${caseId}/corrections`, { body: { kind: r.kind, value: corr[r.kind]?.value || "", note: corr[r.kind]?.note || "" } }); setCorr({ ...corr, [r.kind]: { value: "", note: "" } }); load(); } catch (e: any) { setErr(e.message); } }}>Save my correction</button>
                </div>)}
              {role === "partner" && r.entries.filter((e: any) => e.source === "correction" && !e.approved).map((e: any) => <button key={e.correction_id} className="ghost small" onClick={() => api(`/api/corrections/${e.correction_id}/confirm`, { method: "POST" }).then(load)}>Partner: confirm “{e.value}”</button>)}
            </td>
            <td><span className={"chip " + (r.status.includes("needs review") ? "bad" : r.status.startsWith("Unknown") ? "unk" : "ok")}>{r.status}</span></td>
          </tr>))}
      </tbody></table>

      {open && (
        <div className="box source" id="rt-source">
          <div className="row between"><b>{open.entry.file_name} - version {open.entry.version_no}</b><button className="ghost small" onClick={() => setOpen(null)}>close</button></div>
          {open.text.badge && <div className="chip badge">{open.text.badge}</div>}
          {open.text.blocks.map((b: any, i: number) => {
            const hit = i === open.entry.block_index;
            const t = plain(b.markup);
            return <div key={b.id} className={"sblock t-" + b.type}>{hit ? <>{t.slice(0, open.entry.start)}<mark>{t.slice(open.entry.start, open.entry.end)}</mark>{t.slice(open.entry.end)}</> : t}</div>;
          })}
        </div>)}

      <h4>After a replacement file arrives</h4>
      <p className="small">Upload the new version of a file in Documents (⋯ menu, “Upload new version”). Old links keep opening the old version (labelled “Older version”). Then check which references still hold:</p>
      <div className="row">{files.filter((f) => f.versions.length > 1).map((f) => <button key={f.id} className="ghost" onClick={async () => setRefs({ name: f.name, ...(await api(`/api/files/${f.id}/reference-check`)) })}>Check references against newest {f.name}</button>)}</div>
      {refs && <div className="box"><b>References from older versions of {refs.name}</b>
        {refs.findings.map((f: any) => <div key={f.finding_id} className="small"><span className={"chip " + (f.status === "valid" ? "ok" : "bad")}>{f.status === "valid" ? "still valid" : "needs another review"}</span> {f.kind.replace("_", " ")} (v{f.old_version}: {f.old_value || "not agreed"}) - {f.why}</div>)}
        {refs.comments.map((c: any) => <div key={c.comment_id} className="small"><span className={"chip " + (c.status === "valid" ? "ok" : "bad")}>{c.status === "valid" ? "comment still valid" : "comment needs another review"}</span> “{c.quote.slice(0, 50)}” - {c.why}</div>)}</div>}
    </div>
  );
}
