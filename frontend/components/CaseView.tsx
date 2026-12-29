"use client";
import { Fragment, useEffect, useRef, useState } from "react";
import { api, apiBlob, download, fmtTime } from "../lib/api";
import ReviewTable from "./ReviewTable";
import CaseHome from "./CaseHome";
import MatterPulse from "./MatterPulse";
import Icon from "../lib/icons";
import Menu from "./Menu";
import { grouped } from "../lib/activity";
import { draftName, stateName } from "../lib/names";

// the everyday screens are tabs; the rest sit under "More"
const MAIN = ["home", "documents", "reviews", "pulse", "context"];
const MORE = ["review-table", "team", "activity"];
const TAB_LABEL: any = { home: "Home", documents: "Documents", reviews: "Approvals", pulse: "Matter Pulse", context: "Client instructions", "review-table": "Values to check", team: "Team", activity: "Activity" };

export default function CaseView({ caseId, tab, me, go }: { caseId: string; tab: string; me: any; go: (h: string) => void }) {
  const [shown, setShown] = useState(40);       // activity lines on screen
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState("");              // an action that failed; stays until the next action
  const [loadErr, setLoadErr] = useState("");
  const [notice, setNotice] = useState("");
  const [pending, setPending] = useState<any[]>([]);
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<any[] | null>(null);
  const [pdf, setPdf] = useState<{ url: string; name: string } | null>(null);
  const [invite, setInvite] = useState<any>(null);
  const [newRev, setNewRev] = useState({ source: "", target: "", title: "" });
  const [ctxText, setCtxText] = useState(""); const [ctxSrc, setCtxSrc] = useState("");
  const [toReview, setToReview] = useState<number | null>(null);
  // the header count; left out if this role may not see the review table
  useEffect(() => { api(`/api/cases/${caseId}/review-table`).then((rows: any[]) => setToReview(rows.filter((r) => r.status.includes("needs review")).length)).catch(() => setToReview(null)); }, [caseId, tab]);

  const load = async () => {
    try { setD(await api(`/api/cases/${caseId}`)); setLoadErr(""); }
    catch (e: any) {
      setLoadErr(e.message);
      if (e.code === "access_revoked" || e.code === "not_found") { setD(null); setPdf(null); setHits(null); setPending([]); }   // nothing of the case stays on screen
    }
  };
  useEffect(() => { load(); const t = setInterval(load, 5000); return () => clearInterval(t); /* eslint-disable-next-line */ }, [caseId]);
  const loadPending = () => api(`/api/cases/${caseId}/invitations`).then(setPending).catch(() => setPending([]));
  useEffect(() => { if (tab === "team" && d?.role === "partner") loadPending(); /* eslint-disable-next-line */ }, [tab, d?.role, invite]);
  const run = async (fn: () => Promise<any>) => { setErr(""); setNotice(""); try { await fn(); } catch (e: any) { setErr(e.message); } await load(); };

  if (!d) return <div className="page">{loadErr ? <div className="banner danger" role="alert">{loadErr} <a href="#/">Back</a></div> : <p className="empty">Loading…</p>}</div>;
  const isPartner = d.role === "partner", canUpload = d.role !== "invited_reviewer";
  const mayOpen = (t: string) => (t !== "context" && t !== "pulse") || canUpload;            // client instructions are the firm's business
  const tabs = MAIN.filter(mayOpen), more = MORE.filter(mayOpen);
  const asked = tab === "branches" ? "documents" : tab;                                      // copies are listed under each document
  const tab_ = tabs.includes(asked) || more.includes(asked) ? asked : "home";
  const tabButton = (t: string) => <button key={t} data-tab={t} className={t === tab_ ? "on" : ""} aria-current={t === tab_ ? "page" : undefined} onClick={() => go(`#/case/${caseId}/${t}`)}>{TAB_LABEL[t]}</button>;
  const tree = d.tree;
  const kids = (parent: string | null) => tree.folders.filter((f: any) => f.parent_id === parent);
  const filesIn = (folder: string | null) => tree.files.filter((f: any) => f.folder_id === folder);
  const allFolders = tree.folders;

  const upload = async (folderId: string | null, file: File) => { const f = new FormData(); f.append("file", file); if (folderId) f.append("folder_id", folderId); const r = await api(`/api/cases/${caseId}/files`, { form: f }); if (r.warnings?.length) setNotice(r.warnings.join(" ")); };
  const closePreview = () => { setPdf(null); if (window.location.hash.includes("?text=")) go(`#/case/${caseId}/documents`); };
  const showPdf = async (v: any, name: string) => { const b = await apiBlob(`/api/file-versions/${v.id}/preview`); go(`#/case/${caseId}/documents`); setPdf({ url: URL.createObjectURL(b), name }); };

  const makeDraft = async (f: any, v: any, name?: string) => {
    const t = await api(`/api/file-versions/${v.id}/text`);
    if (t.warnings?.length) alert("Please note before editing:\n\n" + t.warnings.join("\n"));
    const r = await api(`/api/files/${f.id}/import`, { method: "POST", body: name ? { name } : undefined });
    go("#/branch/" + r.branch_id);
  };

  const draftsOf = (f: any) => d.documents.filter((x: any) => x.file_id === f.id);   // a newer version can have its own draft

  // one flat numbered list; a folder is a heading that carries its full path
  let row = 0;
  const renderFolder = (parent: string | null, trail: string[]): any => (
    <Fragment>
      {filesIn(parent).map((f: any) => {
        const latest = f.versions[f.versions.length - 1];
        const isPdf = latest?.mime === "application/pdf";
        row += 1;
        return (
          <div key={f.id} className="item" style={{ "--i": Math.min(row, 10) } as any}>
            <span className="num">{String(row).padStart(2, "0")}</span>
            <div className="itemName"><b>{f.name}</b>
              <span className="small">{isPdf ? "PDF" : "Word"}, {latest ? new Date(latest.uploaded_at * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short" }) : ""}
                {f.archived && <span className="chip">archived</span>}
                {f.review_source && <span className="chip on" title="Its figures are listed under More, Values to check">values checked</span>}</span>
              {draftsOf(f).some((x: any) => x.branches.length > 1 || draftsOf(f).length > 1) && draftsOf(f).map((x: any) => <span key={x.id} className="small">{draftsOf(f).length > 1 ? x.title : "Copies"}: {x.branches.map((b: any) => <a key={b.id} className="chip" href={"#/branch/" + b.id}>{draftName(b.name)}</a>)}</span>)}
              {f.versions.length > 1 && <span className="small">versions: {f.versions.map((v: any) => <a key={v.id} href="#" onClick={(e) => { e.preventDefault(); go(`#/case/${caseId}/documents?text=${v.id}`); }}> v{v.version_no}</a>)}</span>}
            </div>
            <div className="fileActions">
              {f.document_id
                ? <button className="link" onClick={() => go("#/branch/" + d.documents.find((x: any) => x.id === f.document_id).branches[0].id)}>Open</button>
                : <button className="link" onClick={() => (isPdf ? run(() => showPdf(latest, f.name)) : go(`#/case/${caseId}/documents?text=${latest.id}`))}>Preview</button>}
              <Menu label={"More actions for " + f.name}>
                {f.document_id && <button onClick={() => (isPdf ? run(() => showPdf(latest, f.name)) : go(`#/case/${caseId}/documents?text=${latest.id}`))}>Preview</button>}
                <button onClick={() => download(`/api/file-versions/${latest.id}/download`, f.name)}>Download</button>
                {f.document_id && !isPdf && canUpload && latest.version_no > 1 && <button onClick={() => run(() => makeDraft(f, latest, `${f.name} (version ${latest.version_no})`))}>New draft from version {latest.version_no}</button>}
                {canUpload && <button onClick={() => run(() => api(`/api/files/${f.id}/review-source`, { body: { on: !f.review_source } }))}>{f.review_source ? "Stop checking its values" : "Check its values"}</button>}
                {!f.document_id && !isPdf && canUpload && <button onClick={() => run(() => makeDraft(f, latest))}>Make it editable</button>}
                {canUpload && <label className="btnlike">Upload new version<input type="file" className="vh" accept=".docx,.pdf" onChange={(e) => { const fl = e.target.files?.[0]; if (fl) run(async () => { const fd = new FormData(); fd.append("file", fl); await api(`/api/files/${f.id}/versions`, { form: fd }); }); }} /></label>}
                {canUpload && <button onClick={() => run(() => api(`/api/files/${f.id}/archive`, { body: { on: !f.archived } }))}>{f.archived ? "Restore from archive" : "Archive"}</button>}
                {canUpload && <button onClick={() => { const n = prompt("New file name", f.name); if (n) run(() => api(`/api/files/${f.id}/rename`, { body: { name: n } })); }}>Rename</button>}
                {canUpload && <select aria-label="Move file" value="" onChange={(e) => e.target.value !== "" && run(() => api(`/api/files/${f.id}/move`, { body: { parent_id: e.target.value === "root" ? null : e.target.value } }))}>
                  <option value="">Move to…</option><option value="root">(top level)</option>{allFolders.map((x: any) => <option key={x.id} value={x.id}>{x.name}</option>)}</select>}
              </Menu>
            </div>
          </div>);
      })}
      {kids(parent).map((f: any) => (
        <Fragment key={f.id}>
          <div className="folderHead"><h4>{[...trail, f.name].join(" / ")}</h4>
            {canUpload && <Menu label={"More actions for folder " + f.name}>
              <button onClick={() => { const n = prompt("New name", f.name); if (n) run(() => api(`/api/folders/${f.id}/rename`, { body: { name: n } })); }}>Rename</button>
              <button onClick={() => { const n = prompt("Sub-folder name"); if (n) run(() => api(`/api/cases/${caseId}/folders`, { body: { name: n, parent_id: f.id } })); }}>New sub-folder</button>
              <label className="btnlike">Upload here<input type="file" className="vh" accept=".docx,.pdf" onChange={(e) => e.target.files?.[0] && run(() => upload(f.id, e.target.files![0]))} /></label>
              <select aria-label="Move folder" value="" onChange={(e) => e.target.value !== "" && run(() => api(`/api/folders/${f.id}/move`, { body: { parent_id: e.target.value === "root" ? null : e.target.value } }))}>
                <option value="">Move to…</option><option value="root">(top level)</option>{allFolders.filter((x: any) => x.id !== f.id).map((x: any) => <option key={x.id} value={x.id}>{x.name}</option>)}
              </select>
            </Menu>}
          </div>
          {renderFolder(f.id, [...trail, f.name])}
        </Fragment>))}
    </Fragment>
  );

  return (
    <div className="shell">
      <header className={"band" + (tab_ === "home" ? " big" : "")}>
        <div>
          <a href="#/" className="back" onClick={(e) => { e.preventDefault(); go("#/"); }}><Icon name="back" />All cases</a>
          <h1>{d.case.name}</h1>
          <p>{d.case.client}. You are {d.role === "invited_reviewer" ? "an invited reviewer" : d.role === "editor" ? "an editor" : "a partner"}.</p>
        {tab_ === "home" && <dl className="stats">
          <div><dt>documents</dt><dd>{tree.files.length}</dd></div>
          <div><dt>open tasks</dt><dd>{d.tasks.filter((t: any) => !t.done).length}</dd></div>
          <div><dt>{d.role === "partner" ? "to approve" : "in review"}</dt><dd>{d.reviews.filter((r: any) => r.state === "In Review").length}</dd></div>
          {toReview !== null && <div><dt>values to check</dt><dd>{toReview}</dd></div>}
          <div><dt>people</dt><dd>{d.team.filter((m: any) => m.active).length}</dd></div>
        </dl>}
        </div>
      </header>
      <div className="desk">
      <nav className="caseTabs">{tabs.map(tabButton)}<Menu label="More screens" text={more.includes(tab_) ? TAB_LABEL[tab_] : "More"} on={more.includes(tab_)}>{more.map(tabButton)}</Menu></nav>
      <div className="content">
      <div className="contentHead">
        {tab_ !== "home" && <h3>{TAB_LABEL[tab_]}</h3>}
        <span className="grow" />
        <input data-tour="search" placeholder="Search this case…" aria-label="Search this case" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && api(`/api/search?q=${encodeURIComponent(q)}&case_id=${caseId}`).then(setHits)} />
        <button className="ghost" onClick={() => api(`/api/search?q=${encodeURIComponent(q)}&case_id=${caseId}`).then(setHits)}><Icon name="search" />Search</button>
      </div>
      {(err || loadErr) && <div className="banner danger" role="alert">{err || loadErr}</div>}
      {notice && <div className="banner warn" role="status">{notice}</div>}
      {hits && <div className="box"><b>{hits.length} result(s)</b> <button className="ghost small" onClick={() => setHits(null)}>close</button>
        {hits.map((h, i) => <div key={i}><Icon name="file" /> {h.branch_id ? <a href={"#/branch/" + h.branch_id}>{h.name}</a>
          : h.version_id ? <button className="link" onClick={() => (h.name.toLowerCase().endsWith(".pdf") ? run(() => showPdf({ id: h.version_id }, h.name)) : go(`#/case/${caseId}/documents?text=${h.version_id}`))}>{h.name}</button> : h.name} <span className="small">…{h.snippet}…</span></div>)}</div>}

      {tab_ === "home" && <CaseHome caseId={caseId} d={d} me={me} run={run} go={go} />}

      {tab_ === "pulse" && <MatterPulse caseId={caseId} d={d} me={me} run={run} go={go} />}

      {tab_ === "documents" && (
        <div>
          {canUpload && <div className="row ftBar"><button className="ghost" onClick={() => { const n = prompt("Folder name"); if (n) run(() => api(`/api/cases/${caseId}/folders`, { body: { name: n } })); }}>+ New folder</button>
            <label data-tour="upload" className="btnlike" title=".docx or .pdf, up to 10 MB"><Icon name="up" />Upload file<input type="file" className="vh" accept=".docx,.pdf" onChange={(e) => e.target.files?.[0] && run(() => upload(null, e.target.files![0]))} /></label></div>}
          {tree.files.length === 0 && tree.folders.length === 0 && <p className="empty">No documents in this case yet.</p>}
          <div className="list">{renderFolder(null, [])}</div>
          <Preview pdf={pdf} setErr={setErr} onClose={closePreview} />
        </div>)}

      {tab_ === "team" && (
        <div>
          <div className="tablewrap" data-tour="team"><table><thead><tr><th>Person</th><th>Role</th><th></th></tr></thead><tbody>
            {d.team.map((m: any) => <tr key={m.user_id} className={m.active ? "" : "revoked"}><td>{m.name} <span className="small">({m.username})</span></td>
              <td>{isPartner && m.active ? <select value={m.role} onChange={(e) => run(() => api(`/api/cases/${caseId}/members/${m.user_id}`, { method: "PATCH", body: { role: e.target.value } }))}><option value="partner">partner</option><option value="editor">editor</option><option value="invited_reviewer">invited reviewer</option></select> : m.active ? m.role.replace("_", " ") : "access removed"}</td>
              <td>{isPartner && m.active && m.user_id !== me.id && <button className="ghost small" onClick={() => confirm(`Remove ${m.name} from this case? Their open tabs are cut off immediately.`) && run(() => api(`/api/cases/${caseId}/members/${m.user_id}`, { method: "DELETE" }))}>Remove access</button>}</td></tr>)}
          </tbody></table></div>
          {isPartner && <div className="box"><b>Invite someone to this case</b>
            <div className="row"><input id="inv-email" placeholder="their email" /><select id="inv-role"><option value="invited_reviewer">invited reviewer</option><option value="editor">editor</option></select>
              <button onClick={() => run(async () => setInvite(await api(`/api/cases/${caseId}/invitations`, { body: { email: (document.getElementById("inv-email") as HTMLInputElement).value, role: (document.getElementById("inv-role") as HTMLSelectElement).value } })))}>Create invitation</button></div>
            {invite && <div className="banner">One-time token (shown once, single use, expires in 72 hours): <code>{invite.token}</code><div className="small">Or send this link: <code>{window.location.origin + "/#/?invite=" + invite.token}</code></div></div>}</div>}
          {isPartner && pending.length > 0 && <div className="box"><b>Invitations not used yet</b>
            {pending.map((i) => <div key={i.id} className="row between"><span>{i.email} <span className="small">({i.role.replace("_", " ")}, expires {fmtTime(i.expires_at)})</span></span>
              <button className="ghost small" onClick={() => run(async () => { await api(`/api/invitations/${i.id}`, { method: "DELETE" }); await loadPending(); })}>Cancel invitation</button></div>)}</div>}
          <p className="small">The invited person signs in and pastes the token on their “Your cases” page.</p>
        </div>)}

      {tab_ === "reviews" && (
        <div>
          {d.reviews.map((r: any) => <div key={r.id} className="row box"><a href={"#/review/" + r.id}><b>{r.title}</b></a><span className={"chip st-" + r.state.replace(/ /g, "")}>{stateName(r.state)}</span></div>)}
          {d.reviews.length === 0 && <p className="empty">Nothing is waiting for approval.{canUpload && " To ask for one: open a document, press “Work on my own copy”, make your change, then “Send for partner approval”."}</p>}
          {canUpload && d.documents.length > 0 && (
            <details className="more"><summary>Ask for approval of another copy</summary><div className="box">
              <div className="row">
                <select aria-label="Changes from" value={newRev.source} onChange={(e) => setNewRev({ ...newRev, source: e.target.value })}><option value="">Changes from…</option>{d.documents.flatMap((x: any) => x.branches.map((b: any) => <option key={b.id} value={b.id}>{x.title}: {draftName(b.name)}</option>))}</select>
                <span>into</span>
                <select aria-label="Into" value={newRev.target} onChange={(e) => setNewRev({ ...newRev, target: e.target.value })}><option value="">Into…</option>{d.documents.flatMap((x: any) => x.branches.map((b: any) => <option key={b.id} value={b.id}>{x.title}: {draftName(b.name)}</option>))}</select>
                <input placeholder="Title" value={newRev.title} onChange={(e) => setNewRev({ ...newRev, title: e.target.value })} />
                <button onClick={() => run(async () => { const r = await api("/api/reviews", { body: { source_branch_id: newRev.source, target_branch_id: newRev.target, title: newRev.title || "Review" } }); go("#/review/" + r.id); })}>Create</button></div></div></details>)}
        </div>)}

      {tab_ === "review-table" && <ReviewTable caseId={caseId} role={d.role} files={tree.files} go={go} />}

      {tab_ === "context" && (
        <div>
          <p className="small">What the client has asked for. Drafts are checked against these. When you use AI rewrite, they may be sent (with their source) to the AI service for this case only, and changing one marks older AI suggestions “context changed”.</p>
          {d.context.map((c: any) => <div key={c.id} className="box row between"><div>{c.text}<div className="small">Source: {c.source}, version {c.version}</div>
            {c.client_updates?.map((u: any) => <div key={u.kind} className="small warnText">The client has since confirmed {u.value} ({fmtTime(u.at)}). The draft is checked against that.</div>)}</div>
            {canUpload && <div className="row"><button className="ghost small" onClick={() => { const t = prompt("Correct the instruction", c.text); if (t) run(() => api(`/api/context/${c.id}`, { method: "PUT", body: { text: t, source: c.source } })); }}>Correct</button>
              <button className="ghost small" onClick={() => run(() => api(`/api/context/${c.id}`, { method: "DELETE" }))}>Delete</button></div>}</div>)}
          {canUpload && <div className="box"><input placeholder="Instruction" value={ctxText} onChange={(e) => setCtxText(e.target.value)} /><input placeholder="Source (document name)" value={ctxSrc} onChange={(e) => setCtxSrc(e.target.value)} />
            <button disabled={!ctxText.trim()} onClick={() => run(async () => { await api(`/api/cases/${caseId}/context`, { body: { text: ctxText, source: ctxSrc || "added by hand" } }); setCtxText(""); setCtxSrc(""); })}>Add</button></div>}
          {isPartner && <div className="box small"><b>AI services for this case.</b> The demo (prepared replies) stays on this computer.
            <label style={{ display: "flex", gap: 8, alignItems: "center", margin: "8px 0" }}><input type="checkbox" style={{ flex: "none", width: "auto" }} checked={!!d.ai_gemini?.allowed} onChange={(e) => run(() => api(`/api/cases/${caseId}/ai-services`, { method: "PUT", body: { provider: "gemini", allowed: e.target.checked } }))} /> Allow Google Gemini to receive selected text and case instructions</label>
            {!d.ai_gemini?.configured && <div>Gemini is not set up on this server (no GEMINI_API_KEY).</div>}</div>}
        </div>)}

      {tab_ === "activity" && (<>
        <ul className="feed" data-tour="activity">
          {grouped<any>(d.activity).slice(0, shown).map((g, i) => <li key={i}>
            <span><b>{g.first.actor}</b> {g.text}{g.times > 1 ? `, ${g.times} times` : ""}</span>
            <time className="small">{fmtTime(g.first.ts)}</time>
            <details className="more"><summary>Details</summary>{g.all.map((x: any, j: number) => <div key={j} className="small">{x.action}{x.revision ? ", revision " + x.revision.slice(0, 12) : ""}{x.detail !== "{}" ? " " + x.detail : ""}</div>)}</details>
          </li>)}
        </ul>
        {grouped<any>(d.activity).length > shown && <button className="ghost" onClick={() => setShown(shown + 40)}>Show older activity</button>}
        </>)}
      </div>
      </div>
    </div>
  );
}

// One window for both kinds of preview. A Word preview is named in the address (?text=…), a PDF is held in memory.
function Preview({ pdf, onClose, setErr }: { pdf: { url: string; name: string } | null; onClose: () => void; setErr: (m: string) => void }) {
  const [t, setT] = useState<any>(null);
  const box = useRef<HTMLDialogElement>(null);
  const id = typeof window !== "undefined" ? new URLSearchParams(window.location.hash.split("?")[1] || "").get("text") : null;
  useEffect(() => { setT(null); if (id) api(`/api/file-versions/${id}/text`).then(setT).catch((e) => setErr(e.message)); }, [id]);
  const open = !!(pdf || (id && t));
  useEffect(() => { const el = box.current; if (!el) return; if (open && !el.open) el.showModal(); if (!open && el.open) el.close(); }, [open]);
  return (
    <dialog ref={box} className="preview" onClose={onClose} onClick={(e) => e.target === e.currentTarget && onClose()}>
      {open && <>
        <div className="previewHead">
          <div><b>{pdf ? pdf.name : t.file_name}</b>{!pdf && <span className="small">Version {t.version_no}</span>}{!pdf && t.badge && <span className="chip badge">{t.badge}</span>}</div>
          <button className="ghost" onClick={onClose}>Close</button>
        </div>
        {pdf ? <iframe className="pdf" src={pdf.url} title={pdf.name} /> : <div className="previewText">
          {t.available ? t.blocks.map((b: any) => <div key={b.id} className={"sblock t-" + b.type} dangerouslySetInnerHTML={{ __html: b.markup }} />) : <p>Source unavailable.</p>}
          {t.warnings?.map((w: string) => <div className="small warnText" key={w}>{w}</div>)}</div>}
      </>}
    </dialog>
  );
}
