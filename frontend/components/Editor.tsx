"use client";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api, applyStyle, download, editOffset, fmtTime, fromEdit, hasBrokenTag, moveCaret, plain, plainOffset, toEdit } from "../lib/api";
import { useSharedDoc, Block } from "../lib/useSharedDoc";
import { useBlockDrag } from "../lib/useBlockDrag";
import { initials, tint } from "../lib/people";
import { groupHistory, Entry } from "../lib/history";
import ClauseStory from "./ClauseStory";
import AskClient from "./AskClient";
import Menu from "./Menu";
import InstructionCheck from "./InstructionCheck";
import AIPanel from "./AIPanel";
import SourcePanel from "./SourcePanel";
import Icon from "../lib/icons";
import Comments, { type Compose } from "./Comments";
import { sendForApproval } from "../lib/approval";
import { draftName, snippet, stateName } from "../lib/names";

const TYPES = [["paragraph", "Paragraph"], ["title", "Title"], ["heading|1", "Heading 1"], ["heading|2", "Heading 2"], ["heading|3", "Heading 3"], ["bullet", "Bullet"], ["number", "Numbered"]];
// history counts typing as one entry until the person stops for this long
const PAUSES: [number, string][] = [[10, "10 seconds"], [30, "30 seconds"], [120, "2 minutes"], [600, "10 minutes"]];
const STATUS_LABEL: any = { connecting: "Connecting…", saved: "Saved", saving: "Saving…", offline: "Offline - unsent changes kept here", revoked: "Access removed", error: "Not saved - see message" };

function selectionOf(blockId: string, markup: string) {
  const ta = document.getElementById("ta-" + blockId) as HTMLTextAreaElement | null;
  if (!ta || ta.selectionStart === ta.selectionEnd) return null;
  const s = plainOffset(markup, ta.selectionStart);
  const e = plainOffset(markup, ta.selectionEnd);
  if (s === e) return null;
  return { start: s, end: e, text: plain(markup).slice(s, e) };
}

// A paragraph with bold/italic is shown formatted until it is used. Clicking or dragging on it moves to the
// edit box with the cursor in the same place, or the same words selected.
function editFormatted(view: HTMLElement, blockId: string, markup: string) {
  const ta = document.getElementById("ta-" + blockId) as HTMLTextAreaElement | null;
  if (!ta) return;
  let start = plain(markup).length, end = start;
  const sel = window.getSelection();
  if (sel && sel.rangeCount && view.contains(sel.anchorNode) && view.contains(sel.focusNode)) {
    const range = sel.getRangeAt(0);
    const before = document.createRange();
    before.setStart(view, 0);
    before.setEnd(range.startContainer, range.startOffset);
    start = before.toString().length;
    end = start + range.toString().length;
  }
  ta.focus();
  ta.setSelectionRange(editOffset(markup, start, start === end ? "end" : "start"), editOffset(markup, end, "end"));
}

// A textarea that keeps the cursor in place when the text changes under it (another person's edit).
// A plain controlled textarea would jump to the end.
function ParagraphBox({ value, ...props }: { value: string } & React.TextareaHTMLAttributes<HTMLTextAreaElement>) {
  const ref = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const ta = ref.current!;
    const before = ta.value;
    if (before === value) return;          // the user's own typing is already in the box
    const start = ta.selectionStart, end = ta.selectionEnd;
    ta.value = value;
    const block = ta.closest(".block");
    if (block && document.activeElement !== ta) { block.classList.remove("changed"); void (block as HTMLElement).offsetWidth; block.classList.add("changed"); }
    if (document.activeElement === ta) ta.setSelectionRange(moveCaret(before, value, start), moveCaret(before, value, end));
  }, [value]);
  return <textarea ref={ref} defaultValue={value} {...props} />;
}

export default function Editor({ branchId, me, go }: { branchId: string; me: any; go: (h: string) => void }) {
  const doc = useSharedDoc(branchId, me.id);
  const [info, setInfo] = useState<any>(null);
  const [caseInfo, setCaseInfo] = useState<any>(null);
  const [wanted] = useState(() => new URLSearchParams(window.location.hash.split("?")[1] || "").get("block") || "");     // opened from "For you"
  const [wantStory] = useState(() => new URLSearchParams(window.location.hash.split("?")[1] || "").has("story"));     // opened from Matter Pulse
  const [tab, setTab] = useState<"source" | "comments" | "ai" | "history" | "ask">(wantStory ? "history" : wanted ? "comments" : "source");
  const [focus, setFocus] = useState<Block | null>(null);
  const [history, setHistory] = useState<any[]>([]);
  const [pause, setPause] = useState(30);
  const [storyFor, setStoryFor] = useState(wantStory ? wanted : "");          // paragraph whose story the History tab shows
  const [askFor, setAskFor] = useState("");            // paragraph the client is being asked about
  const askBox = useRef<HTMLDivElement>(null);         // on a narrow screen the side panel is below the text
  useEffect(() => { if (tab === "ask") askBox.current?.scrollIntoView({ block: "nearest" }); }, [tab, askFor]);
  const [check, setCheck] = useState<any[]>([]);       // client instructions against this draft
  const [composeFor, setComposeFor] = useState<Compose | null>(null);
  const [sending, setSending] = useState(false);
  const [fromRev, setFromRev] = useState("");
  const arrived = useRef(false);
  useEffect(() => {
    if (!composeFor) return;
    setTimeout(() => { const box = document.querySelector<HTMLTextAreaElement>('textarea[aria-label="Your comment"]'); box?.scrollIntoView({ block: "center" }); box?.focus({ preventScroll: true }); }, 30);
  }, [composeFor]);
  const [aiSel, setAiSel] = useState<any>(null);
  const [newBranch, setNewBranch] = useState("");
  const [cmp, setCmp] = useState<any>(null);
  const [err, setErr] = useState("");
  const [note, setNote] = useState("");
  const [own, setOwn] = useState<{ id: string; text: string; seen?: string | null } | null>(null);
  const cmpBox = useRef<HTMLDivElement>(null);
  useEffect(() => { cmpBox.current?.scrollIntoView({ block: "nearest" }); }, [cmp]);

  const loadInfo = async () => {
    try {
      const b = await api(`/api/branches/${branchId}`);
      setInfo(b);
      setCaseInfo(await api(`/api/cases/${b.document.case_id}`));
      setCheck((await api(`/api/branches/${branchId}/instruction-check`)).items);
    } catch (e: any) { setErr(e.message); }
  };
  const loadHistory = async () => { try { setHistory(await api(`/api/branches/${branchId}/history`)); } catch { /* */ } };
  useEffect(() => { loadInfo(); loadHistory(); /* eslint-disable-next-line */ }, [branchId, doc.revision, doc.tick, doc.roleStamp, doc.conflicts.map((c: any) => c.id).join()]);

  const canEdit = info && info.role !== "invited_reviewer" && !doc.revoked;
  useEffect(() => {
    if (!wanted || arrived.current || !doc.blocks.some((b) => b.id === wanted)) return;
    arrived.current = true;
    setTimeout(() => goTo(wanted), 100);
  }, [doc.blocks.length]);
  const official = info?.branches?.find((b: any) => b.name === "main");
  const isOfficial = info?.name === "main";
  const sent = caseInfo?.reviews?.find((r: any) => r.state !== "Merged" && r.source_branch_id === branchId && r.target_branch_id === official?.id);

  const notSaved = () => { if (!doc.hasUnsent()) return false; setErr("Some changes are not saved yet. Go online and wait for “Saved” first."); return true; };
  const makeCopy = async (name: string, from: { from_branch_id?: string; from_revision_id?: string }) => {
    try { const r = await api(`/api/documents/${info.document.id}/branches`, { body: { name, ...from } }); setNewBranch(""); setFromRev(""); go("#/branch/" + r.id); }
    catch (e: any) { setErr(e.message); }
  };
  const myCopy = () => {
    if (notSaved()) return;
    const first = me.name.split(" ")[0], taken = new Set(info.branches.map((b: any) => b.name));
    let name = `${first}'s copy`;
    for (let n = 2; taken.has(name); n++) name = `${first}'s copy ${n}`;
    makeCopy(name, { from_branch_id: branchId });
  };
  const send = async () => {
    if (notSaved() || !official) return;
    setSending(true);
    try {
      const fresh = await api(`/api/cases/${info.document.case_id}`);          // the list on screen may be a few seconds old
      const open = fresh.reviews.find((r: any) => r.state === "In Review" && r.source_branch_id === branchId && r.target_branch_id === official.id);
      if (open) {                                 // a preview that still holds keeps the choices saved in it
        const d = await api(`/api/reviews/${open.id}`);
        if (d.preview && !d.preview.stale) { go("#/review/" + open.id); return; }
      }
      const id = await sendForApproval(api, { sourceBranchId: branchId, targetBranchId: official.id, title: `${info.document.title}: ${info.name}`, reviews: fresh.reviews });
      go("#/review/" + id);
    } catch (e: any) { setErr(e.message); setSending(false); }
  };
  const { drag, start: startDrag } = useBlockDrag(doc.blocks.map((b) => b.id), doc.moveTo);
  const onGripKey = (e: React.KeyboardEvent<HTMLButtonElement>, id: string) => {
    const dir = e.key === "ArrowUp" ? -1 : e.key === "ArrowDown" ? 1 : 0;
    if (!dir) return;
    e.preventDefault();
    doc.move(id, dir);
    setTimeout(() => document.querySelector<HTMLButtonElement>(`#blk-${id} .grip`)?.focus(), 30);
  };
  const canComment = !!info && !doc.revoked;
  const others = doc.places.filter((p) => p.user_id !== me.id);
  const goTo = (blockId: string) => document.getElementById("blk-" + blockId)?.scrollIntoView({ behavior: "smooth", block: "center" });
  const commentsByBlock = useMemo(() => { const m: any = {}; (info?.comments || []).forEach((c: any) => (m[c.block_id] = [...(m[c.block_id] || []), c])); return m; }, [info]);

  const wrap = (b: Block, tag: "b" | "i") => {
    const ta = document.getElementById("ta-" + b.id) as HTMLTextAreaElement | null;
    if (!ta || ta.selectionStart === ta.selectionEnd) { setErr("Select some words first, then press B or I."); return; }
    const s = ta.selectionStart, e = ta.selectionEnd;
    doc.edit(b.id, applyStyle(b.markup, s, e, tag));
  };

  // add a paragraph under this one and put the cursor in it (lists carry on as lists)
  const addAfter = (b: Block) => {
    const id = doc.insertAfter(b.id, b.type === "bullet" || b.type === "number" ? b.type : "paragraph");
    setFocus({ ...b, id, src: undefined });
    setTimeout(() => document.getElementById("ta-" + id)?.focus(), 30);
  };
  const onEnter = (e: React.KeyboardEvent<HTMLTextAreaElement>, b: Block) => {
    if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing || !canEdit) return;
    const t = e.currentTarget;
    if (t.selectionStart !== t.value.length) return;              // in the middle of the text Enter stays a line break
    e.preventDefault();
    if ((b.type === "bullet" || b.type === "number") && !b.markup) doc.retype(b.id, "paragraph", 0);   // Enter on an empty list item ends the list
    else addAfter(b);
  };
  const cur = doc.blocks.find((b) => b.id === focus?.id);   // the paragraph the toolbar acts on

  const resolveConflict = async (id: string, choice: string, text?: string, seen?: string | null) => {
    try { await api(`/api/conflicts/${id}/resolve`, { body: { choice, text, seen } }); doc.resubscribe(); loadInfo(); } catch (e: any) { setErr(e.message); }
  };

  const saveVersion = async () => {
    try { await api(`/api/branches/${branchId}/versions`, { body: { note } }); setNote(""); loadHistory(); } catch (e: any) { setErr(e.message); }
  };
  const entries = useMemo(() => groupHistory(history, pause), [history, pause]);
  const compare = async (a: string, b: string, label: string) => {
    try { setCmp({ ...(await api(`/api/revisions/${a}/compare/${b}`)), label }); } catch (e: any) { setCmp({ error: e.message }); }
  };

  const versionActions = (h: any) => (
    <>
      <div className="row">
        {canEdit && <><button className="ghost small" onClick={async () => { try { await api(`/api/branches/${branchId}/restore`, { body: { revision_id: h.id } }); doc.resubscribe(); loadHistory(); } catch (e: any) { setErr(e.message); } }}>Restore as new version</button>
          <button className="ghost small" onClick={() => setFromRev(h.id)}>Copy from here</button></>}
        {h.id !== history[0]?.id && <button className="ghost small" onClick={() => compare(h.id, history[0].id, `#${h.seq} -> latest`)}>Compare with latest</button>}
      </div>
      {fromRev === h.id && info && (
        <div className="row"><input placeholder="Name for the new copy" aria-label="Name for the copy from this version" id="nbname" autoFocus />
          <button onClick={() => makeCopy((document.getElementById("nbname") as HTMLInputElement).value, { from_revision_id: fromRev })}>Create copy</button></div>
      )}
    </>
  );

  const renderVersion = (h: any) => (
    <div className="hist">
      <div><span className="seq">#{h.seq}{h.branch_id !== branchId && h.branch ? ` of ${h.branch}` : ""}</span> <b>{h.kind}</b> by {h.author}</div>
      <div className="small">{fmtTime(h.created_at)}{h.note ? ", " + h.note : ""}{h.parents.length > 1 ? ", merged " + h.parents.length + " drafts" : ""}</div>
      {versionActions(h)}
    </div>
  );

  // several saves made without a pause: one entry, with each save folded inside
  const renderEntry = (e: Entry) => {
    const last = e.items[0], first = e.items[e.items.length - 1];
    const at = (t: number) => new Date(t * 1000).toLocaleTimeString();
    return (
      <div className="hist">
        <div><span className="seq">#{first.seq} to #{last.seq}{last.branch_id !== branchId && last.branch ? ` of ${last.branch}` : ""}</span> <b>typing</b> by {last.author}</div>
        <div className="small">{new Date(e.from * 1000).toLocaleDateString()}, {at(e.from)} to {at(e.to)}, {e.items.length} saves</div>
        {e.before && <div className="row"><button className="ghost small" onClick={() => compare(e.before!, last.id, `${at(e.from)} to ${at(e.to)}${e.mixed ? " (includes others' edits from that time)" : ""}`)}>Show changes</button></div>}
        {versionActions(last)}
        <details className="more"><summary>Each save</summary>{e.items.slice(1).map((h) => <div key={h.id}>{renderVersion(h)}</div>)}</details>
      </div>
    );
  };

  if (doc.revoked) {
    return (
      <div className="page"><div className="banner danger" role="alert">
        <h2>{doc.revoked.message}</h2>
        <p><b>Your unsent text was NOT saved.</b> The server refused it because you no longer have access to this case. Nothing from this document is kept in this browser any more.</p>
        {doc.revoked.unsent.length > 0 && (<><p>The words you typed but never sent (copy them somewhere safe if you need them):</p>
          {doc.revoked.unsent.map((b) => <pre key={b.id} className="unsent">{plain(b.markup)}</pre>)}</>)}
        <button onClick={() => go("#/")}>Back to my cases</button>
      </div></div>
    );
  }

  return (
    <div className="page wide">
      <a href="#/" onClick={(e) => { e.preventDefault(); go(info ? `#/case/${info.document.case_id}/home` : "#/"); }}><Icon name="back" />Case home</a>
      <h2 className="pageTitle">{info?.document.title} {info && <span className={"chip" + (isOfficial ? " official" : "")}>{isOfficial ? "Official copy" : "Working copy: " + info.name}</span>}</h2>
      {(info?.branches?.length || 0) > 1 && (
        <div className="row small">Copies of this document: {info.branches.map((b: any) => <a key={b.id} className={"chip big" + (b.id === branchId ? " on" : "")} aria-current={b.id === branchId ? "page" : undefined} href={`#/branch/${b.id}`}>{draftName(b.name)}</a>)}</div>
      )}

      <div className="statusbar">
        <span className={"pill " + doc.status} role="status" aria-live="polite" title="Saved appears only after the server confirms">{STATUS_LABEL[doc.status]}</span>
        <span className="presence">Online: {doc.status === "offline" ? "not known while offline" : doc.presence.map((p) => {
          const at = others.find((o) => o.name === p && doc.blocks.some((b) => b.id === o.block_id));
          const face = <><span className="avatar" aria-hidden="true" style={{ background: tint(p) }}>{initials(p)}</span>{p}{p === me.name ? " (you)" : ""}</>;
          return at ? <button type="button" className="person go" key={p} title={`Go to where ${p} is working`} onClick={() => goTo(at.block_id)}>{face}</button>
            : <span className="person" key={p}>{face}</span>;
        })}</span>
        <span className="grow" />
        {doc.forcedOffline && <button onClick={() => doc.setOffline(false)}>Go online</button>}
        <Menu label="More for this document">
          <button onClick={() => download(`/api/branches/${branchId}/export`, "export.docx")}>Download as Word</button>
          {!doc.forcedOffline && <button onClick={() => doc.setOffline(true)}>Go offline (demo)</button>}
        </Menu>
      </div>
      {doc.message && <div className="banner warn" role="alert">{doc.message} <button className="ghost small" onClick={() => doc.setMessage("")}>dismiss</button></div>}
      {err && <div className="banner danger" role="alert">{err} <button className="ghost small" onClick={() => setErr("")}>dismiss</button></div>}
      {info?.role === "invited_reviewer" && <div className="banner" data-tour="readonly">You are an invited reviewer: you can read and comment, not edit.</div>}
      {canEdit && isOfficial && <div className="banner warn row between" data-tour="copy"><span>This is the <b>official copy</b>. What you type here is saved into it straight away, with no partner check.</span>
        <button onClick={myCopy}>Work on my own copy</button></div>}
      {canEdit && !isOfficial && official && <div className="banner row between">
        <span>This is a <b>working copy</b>. The official copy stays as it is until a partner approves.{sent && <> Already sent: <a href={"#/review/" + sent.id}>{stateName(sent.state)}</a>.</>}</span>
        <button disabled={sending} onClick={send}>{sending ? "Sending…" : sent?.state === "Approved" ? "Open the approval" : sent?.state === "In Review" ? "Show the partner the latest text" : "Send for partner approval"}</button></div>}

      {(info?.conflicts || []).map((c: any) => {
        const blk = doc.blocks.find((b) => b.id === c.block_id);
        return (
          <div key={c.id} className="conflict">
            <b>Two edits to the same words ({c.kind.replace(/_/g, " ")}). Neither was discarded - choose what to keep.</b>
            {blk && <div className="small">In: “{plain(blk.markup).slice(0, 70)}…”</div>}
            <div className="cols">
              <div><div className="label">What the document says now</div><div className="box" dangerouslySetInnerHTML={{ __html: c.current ?? "<i>(paragraph deleted)</i>" }} /></div>
              <div><div className="label">Edit by {c.by}</div><div className="box" dangerouslySetInnerHTML={{ __html: c.incoming ?? "<i>(delete this paragraph)</i>" }} /></div>
            </div>
            {canEdit && <div className="row">
              <button onClick={() => resolveConflict(c.id, "current", undefined, c.current)}>Keep current</button>
              <button onClick={() => resolveConflict(c.id, "incoming", undefined, c.current)}>{c.by === me.name ? "Use my later edit" : "Use the other edit"}</button>
              <button className="ghost" onClick={() => setOwn({ id: c.id, text: toEdit(c.current || c.incoming || ""), seen: c.current })}>Write combined text…</button>
            </div>}
            {canEdit && own?.id === c.id && (<>
              <textarea rows={4} aria-label="Combined text" value={own!.text} onChange={(e) => setOwn({ ...own!, text: e.target.value })} />
              <div className="row"><button disabled={!own!.text.trim()} onClick={() => resolveConflict(c.id, "custom", fromEdit(own!.text), own!.seen)}>Save combined text</button><button className="ghost" onClick={() => setOwn(null)}>Cancel</button></div></>)}
          </div>
        );
      })}

      <div className="split">
        <div>
          <div className="toolbar" role="toolbar" aria-label="Paragraph tools"
            onMouseDown={(e) => { if ((e.target as HTMLElement).closest("button, summary")) e.preventDefault(); /* keep the text selection */ }}>
            <select aria-label="Paragraph style" disabled={!canEdit || !cur} value={cur ? (cur.type === "heading" ? `heading|${cur.level || 2}` : cur.type) : "paragraph"}
              onChange={(e) => { const [t, l] = e.target.value.split("|"); if (cur) doc.retype(cur.id, t, Number(l || 0)); }}>
              {TYPES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
            {canEdit && <>
              <span className="sep" />
              <button className="tool" title="Bold" aria-label="Bold" disabled={!cur} onClick={() => cur && wrap(cur, "b")}><b>B</b></button>
              <button className="tool" title="Italic" aria-label="Italic" disabled={!cur} onClick={() => cur && wrap(cur, "i")}><i>I</i></button></>}
            <span className="sep" />
            {canComment && <button className="tool" disabled={!cur} onClick={() => { if (!cur) return; const sel = selectionOf(cur.id, cur.markup); setComposeFor({ blockId: cur.id, start: sel?.start, end: sel?.end, quote: sel?.text || snippet(plain(cur.markup)) }); setTab("comments"); }}><Icon name="comment" />Comment</button>}
            {canEdit && <button className="tool" disabled={!cur} onClick={() => { if (!cur) return; const sel = selectionOf(cur.id, cur.markup); if (!sel) { setErr("Select a sentence in the box first, then press Rewrite."); return; } setAiSel({ blockId: cur.id, ...sel }); setTab("ai"); }}><Icon name="pen" />AI rewrite</button>}
            <button className="tool" title="Who changed this paragraph, why, and who approved it" disabled={!cur} onClick={() => { if (cur) { setStoryFor(cur.id); setTab("history"); } }}>History</button>
            {canEdit && caseInfo?.case?.id && <button className="tool ask" title="Send this paragraph to the client with a question" disabled={!cur} onClick={() => { if (cur) { setAskFor(cur.id); setTab("ask"); } }}>Ask client</button>}
            {canEdit && <Menu label="Move, add or delete this paragraph">
              <button disabled={!cur} onClick={() => cur && doc.move(cur.id, -1)}><Icon name="up" />Move up</button>
              <button disabled={!cur} onClick={() => cur && doc.move(cur.id, 1)}><Icon name="down" />Move down</button>
              <button disabled={!cur} onClick={() => cur && addAfter(cur)}><Icon name="plus" />Add paragraph below</button>
              <button disabled={!cur} onClick={() => { if (cur && confirm("Delete this paragraph?")) doc.remove(cur.id); }}><Icon name="close" />Delete paragraph</button>
            </Menu>}
            <span className="grow" />
            <span className="small">{!cur ? "Click a paragraph first" : null}</span>
          </div>
          <InstructionCheck items={check} goToBlock={goTo} onAsk={canEdit ? (id) => { setAskFor(id); setTab("ask"); goTo(id); } : undefined} />
          <div className={"paper" + (canEdit ? " editable" : "") + (drag ? " dragging" : "")}>
            {doc.blocks.map((b) => {
              const formatted = /<[bi]>/.test(b.markup);
              const count = (commentsByBlock[b.id] || []).length;
              const here = Array.from(new Set(others.filter((p) => p.block_id === b.id).map((p) => p.name)));
              return (
                <div key={b.id} id={"blk-" + b.id} className={`block t-${b.type} l${b.level}` + (formatted ? " formatted" : "") + (focus?.id === b.id ? " focus" : "")
                  + (drag?.id === b.id ? " lifted" : "") + (drag && drag.over === b.id && drag.id !== b.id ? (drag.after ? " dropAfter" : " dropBefore") : "") + (here.length ? " peer" : "")}
                  style={here.length ? ({ "--peer": tint(here[0]) } as React.CSSProperties) : undefined}>
                  {here.length > 0 && <div className="whoHere">{here.map((n) => <span key={n} style={{ background: tint(n) }}>{n}</span>)}</div>}
                  {canEdit && <button type="button" className="grip" title="Drag to move this paragraph (or press the up and down arrow keys)" aria-label="Move this paragraph"
                    onPointerDown={startDrag(b.id)} onKeyDown={(e) => onGripKey(e, b.id)}><span aria-hidden="true">⠿</span></button>}
                  {/* Three layers in one grid cell: a hidden copy that sets the height, the edit box, and the formatted view. */}
                  <div className="body">
                    <div className="sizer" aria-hidden="true">{toEdit(b.markup) + "\u200b"}</div>
                    <ParagraphBox id={"ta-" + b.id} aria-label="Paragraph text" placeholder="Empty paragraph" rows={1} readOnly={!canEdit} value={toEdit(b.markup)}
                      onFocus={() => { setFocus(b); doc.setPlace(b.id); }} onBlur={() => doc.saveNow()} onKeyDown={(e) => onEnter(e, b)} onChange={(e) => doc.edit(b.id, fromEdit(e.target.value))} />
                    {formatted && <div className="view" dangerouslySetInnerHTML={{ __html: b.markup }}
                      onMouseUp={(e) => { if (e.button === 0) editFormatted(e.currentTarget, b.id, b.markup); }} />}
                  </div>
                  {count > 0 && <div className="note"><button className="chip" title="Show comments" onClick={() => setTab("comments")}>{count} comment(s)</button></div>}
                  {canEdit && hasBrokenTag(b.markup) && <div className="small warnText">A bold/italic tag is incomplete, so it is kept as ordinary characters. Complete it, e.g. &lt;b&gt;word&lt;/b&gt;.</div>}
                  {doc.heldIds.includes(b.id) && <div className="small badText">NOT saved: the server refused this paragraph.</div>}
                </div>
              );
            })}
            {canEdit && <button className="ghost small addEnd" onClick={() => doc.insertAfter(doc.blocks.length ? doc.blocks[doc.blocks.length - 1].id : null)}><Icon name="plus" />Add paragraph at end</button>}
          </div>
          {canEdit && info && (
            <div className="row newBranch">
              <input aria-label="Name for a new copy" placeholder="Name a new copy of this draft…" value={newBranch} onChange={(e) => setNewBranch(e.target.value)} />
              <button className="ghost" onClick={() => { if (!notSaved()) makeCopy(newBranch, { from_branch_id: branchId }); }}>Create copy</button>
            </div>
          )}
        </div>

        <div className="side">
          <div className="tabs">
            {(["source", "comments", "ai", "history"] as const).map((t) => <button key={t} data-side={t} className={tab === t ? "on" : ""} aria-pressed={tab === t} onClick={() => { setTab(t); if (t === "history") loadHistory(); }}>{t === "ai" ? "AI rewrite" : t[0].toUpperCase() + t.slice(1)}</button>)}
          </div>
          {tab === "source" && <SourcePanel info={info} caseInfo={caseInfo} focusSrc={focus?.src} />}
          <div hidden={tab !== "comments"}><Comments branchId={branchId} info={info} team={caseInfo?.team || []} me={me} composeFor={composeFor} setComposeFor={setComposeFor} reload={loadInfo} setErr={setErr} goToBlock={goTo} /></div>      {/* stays mounted so a half-typed comment is not lost */}
          {tab === "ai" && <AIPanel branchId={branchId} selection={aiSel} caseInfo={caseInfo} canEdit={!!canEdit} onChanged={() => { doc.resubscribe(); loadInfo(); }} />}
          {tab === "ask" && (() => {
            const b = doc.blocks.find((x) => x.id === askFor);
            return (
              <div ref={askBox}>
                <div className="row between"><b>Ask the client</b><button className="ghost small" onClick={() => setTab("source")}>Close</button></div>
                {b && caseInfo?.case?.id
                  ? <><blockquote className="wording">{plain(b.markup)}</blockquote>
                    <AskClient key={b.id} caseId={caseInfo.case.id} branchId={branchId} blockId={b.id} wording={plain(b.markup)} saving={doc.status !== "saved"} onSent={loadHistory} /></>
                  : <p className="small">This paragraph is no longer in this copy.</p>}
              </div>
            );
          })()}
          {tab === "history" && storyFor && <ClauseStory key={storyFor} branchId={branchId} blockId={storyFor} tick={`${doc.revision}:${doc.tick}`} onClose={() => setStoryFor("")} />}
          {tab === "history" && !storyFor && (
            <div>
              <p className="small">Every saved version is permanent. Restoring creates a NEW version after the latest one.</p>
              {cmp && (
                <div className="box" ref={cmpBox}>
                  <div className="row between"><b>Comparison {cmp.label}</b><button className="ghost small" onClick={() => setCmp(null)}>Close</button></div>
                  {cmp.error && <div className="banner danger">{cmp.error}</div>}
                  {cmp.changes && cmp.changes.length === 0 && <p className="small">No differences.</p>}
                  {cmp.changes && <p className="small">{cmp.unchanged} paragraph(s) unchanged. <span className="diff insert">Green underlined</span> = added, <span className="diff delete">red struck out</span> = removed.</p>}
                  {cmp.changes && cmp.changes.map((c: any) => (
                    <div key={c.block_id} className="change">
                      <span className="chip">{c.status}{c.moved ? " + moved" : ""}</span> {c.note ? <i>({c.note}) </i> : null}
                      {c.diff.map((d: any, i: number) => <span key={i} className={"diff " + d.op}>{d.text}</span>)}
                    </div>
                  ))}
                </div>
              )}
              {canEdit && (
                <div className="row">
                  <input placeholder="What changed? (change note)" aria-label="Change note" value={note} onChange={(e) => setNote(e.target.value)} />
                  <button className="ghost" disabled={!note.trim() || doc.status !== "saved"} onClick={saveVersion}>Save version</button>
                </div>)}
              <label className="row small">One entry until typing stops for
                <select aria-label="Pause that starts a new history entry" value={pause} onChange={(e) => setPause(Number(e.target.value))}>
                  {PAUSES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </label>
              {entries.map((e) => <div key={e.key}>{e.items.length > 1 ? renderEntry(e) : renderVersion(e.items[0])}</div>)}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
