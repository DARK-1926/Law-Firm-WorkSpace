"use client";
// Client side of shared editing. Idea (see SPEC section 2):
//  * `local`  = what the user sees/types.   * `base[id]` = the server text each local block was derived from.
//  * An op is the DIFF local-vs-base, sent with a stable op_id. The server merges (3-way) or stores a conflict.
//  * Unsent work lives in localStorage so it survives offline periods and tab reloads.
//  * "Saved" is shown only when nothing is dirty/in flight AND the server confirmed the last op.
import { useCallback, useEffect, useRef, useState } from "react";
import { getToken, newBlockId, uid, wsUrl } from "./api";
import { applyServer, makeOp as buildOp, placeBlock, st, Block, SyncState } from "./sync";

export type { Block } from "./sync";
export type SyncStatus = "connecting" | "saved" | "saving" | "offline" | "revoked" | "error";

type Store = SyncState;
export type Place = { name: string; user_id: string; block_id: string };
const PAUSE_BEFORE_SAVE = 1200, LONGEST_WAIT = 3000;   // milliseconds

export function useSharedDoc(branchId: string | null, userId: string | null) {
  const [blocks, setBlocks] = useState<Block[]>([]);
  const [status, setStatus] = useState<SyncStatus>("connecting");
  const [presence, setPresence] = useState<string[]>([]);
  const [places, setPlaces] = useState<Place[]>([]);    // who is working in which paragraph
  const [conflicts, setConflicts] = useState<any[]>([]);
  const [revoked, setRevoked] = useState<{ unsent: Block[]; message: string } | null>(null);
  const [message, setMessage] = useState<string>("");
  const [revision, setRevision] = useState<string>("");
  const [forcedOffline, setForcedOffline] = useState(false);
  const [roleStamp, setRoleStamp] = useState(0);
  const [tick, setTick] = useState(0);          // bumps on every server push, so comments appear live
  const [heldIds, setHeldIds] = useState<string[]>([]);
  // held = paragraphs whose exact current content the server refused; not re-sent until the user changes them.
  const s = useRef<any>({ held: {}, paused: false, local: [], base: {}, baseType: {}, baseOrder: [], inflight: null, ws: null, connected: false, timer: null, reconn: null, forced: false, dead: false, loaded: false });
  const key = `ws_unsent:${userId}:${branchId}`;

  const render = () => setBlocks([...s.current.local]);
  const dirty = () => !!s.current.inflight || makeOp(true) !== null;
  const sig = (id: string) => { const b = s.current.local.find((x: Block) => x.id === id); return b ? `${b.type}|${b.level}|${b.markup}` : "deleted"; };
  const isHeld = (id: string) => s.current.held[id] !== undefined && s.current.held[id] === sig(id);

  const persist = () => {
    const c = s.current;
    if (c.inflight || makeOp(true)) localStorage.setItem(key, JSON.stringify({ local: c.local, base: c.base, baseType: c.baseType, baseOrder: c.baseOrder, inflight: c.inflight } as Store));
    else localStorage.removeItem(key);
  };

  const makeOp = (all = false): any | null => buildOp(s.current, isHeld, all);

  const send = (m: any) => { try { s.current.ws?.send(JSON.stringify(m)); } catch { /* offline */ } };

  const refreshStatus = () => {
    const c = s.current;
    if (c.dead) return;
    if (!c.connected) setStatus(c.loaded || c.inflight ? "offline" : "connecting");
    else if (c.inflight || (!c.paused && makeOp())) setStatus("saving");
    else setStatus(makeOp(true) ? "error" : "saved");   // something left that the server refused is never "Saved"
  };

  const flush = () => {
    const c = s.current;
    if (!c.connected || c.dead) return;
    if (c.paused) { refreshStatus(); return; }
    if (c.inflight) { send({ type: "op", branch_id: branchId, op: c.inflight }); return; }   // resend the SAME op_id
    const op = makeOp();
    if (!op) { refreshStatus(); return; }
    op.op_id = uid(); op.note = "autosave"; op._order = c.local.map((b: Block) => b.id);
    c.inflight = op; persist(); setStatus("saving");
    send({ type: "op", branch_id: branchId, op });
  };

  const handleRevoked = (why?: string) => {
    const c = s.current;
    const unsent: Block[] = c.local.filter((b: Block) => c.base[b.id] === undefined || b.markup !== c.base[b.id]);
    c.dead = true; c.local = []; c.base = {}; c.baseOrder = []; c.inflight = null; c.held = {};
    setPlaces([]);
    localStorage.removeItem(key);                  // do not keep the case's text in this browser
    try { c.ws?.close(); } catch { /* */ }
    setRevoked({ unsent, message: why || "Your access to this case was removed." });
    setStatus("revoked");
    setBlocks([]); setConflicts([]);
  };

  const connect = () => {
    const c = s.current;
    if (c.dead || c.forced || !branchId) return;
    clearTimeout(c.reconn);                          // never two connections at once
    const ws = new WebSocket(wsUrl());
    c.ws = ws;
    ws.onopen = () => { ws.send(JSON.stringify({ type: "auth", token: getToken() })); };
    ws.onmessage = (ev) => {
      if (c.ws !== ws) return;                       // a connection that has been replaced
      const m = JSON.parse(ev.data);
      if (m.type === "auth_ok") { send({ type: "subscribe", branch_id: branchId }); }
      else if (m.type === "snapshot" || m.type === "update") {
        if (m.branch_id !== branchId) return;
        if (m.type === "snapshot" && !c.loaded && Object.keys(c.base).length === 0 && !c.local.length) {
          c.local = m.blocks.map((b: Block) => ({ ...b }));
          m.blocks.forEach((b: Block) => { c.base[b.id] = b.markup; c.baseType[b.id] = st(b); });
          c.baseOrder = m.blocks.map((b: Block) => b.id);
        } else applyServer(c, m.blocks);
        c.loaded = true; c.connected = true;
        if (m.type === "snapshot" && c.place) send({ type: "focus", branch_id: branchId, block_id: c.place });   // a new connection forgot it
        setTick((n) => n + 1);
        setRevision(m.revision_id); setConflicts(m.open_conflicts || []);
        persist(); render();
        if (m.type === "snapshot") flush();
        refreshStatus();
      } else if (m.type === "op_result") {
        const op = c.inflight;
        if (op && m.result.op_id === op.op_id) {
          (op.changes || []).forEach((x: any) => (c.base[x.block_id] = x.new));
          (op.retypes || []).forEach((x: any) => (c.baseType[x.block_id] = st(x)));
          (op.inserts || []).forEach((x: any) => { c.base[x.block.id] = x.block.markup; c.baseType[x.block.id] = st(x.block); });
          (op.deletes || []).forEach((x: any) => { delete c.base[x.block_id]; delete c.baseType[x.block_id]; });
          if (op._order) c.baseOrder = op._order.filter((id: string) => c.base[id] !== undefined);
          c.inflight = null;
          if (m.result.conflicts?.length) setMessage("Someone else changed the same words. Both versions were kept - see the yellow box to resolve.");
          else if (m.result.auto_merged?.length) setMessage("Your change was combined with someone else's change in the same paragraph. Please read that paragraph once.");
          if (m.result.duplicate || m.result.conflicts?.length || m.result.auto_merged?.length) send({ type: "subscribe", branch_id: branchId });   // refresh from the server
          persist();
          if (!c.timer) flush();                 // still typing: what is new waits for its own pause
          refreshStatus();
        }
      } else if (m.type === "presence") { setPresence(m.users); setPlaces(m.places || []); }
      else if (m.type === "access_revoked") handleRevoked();
      else if (m.type === "op_rejected") {
        const op = c.inflight;
        if (!op || m.op_id !== op.op_id) return;
        if (m.code === "server_error") {                    // temporary (e.g. database busy): retry the SAME op_id
          setMessage("The server could not save just now. Retrying...");
          setStatus("error"); clearTimeout(c.retry); c.retry = setTimeout(flush, 3000);
          return;
        }
        // permanent refusal: stop re-sending it, keep the text on screen and in this browser, let other paragraphs save
        const ids: string[] = m.block_id ? [m.block_id] : [
          ...(op.changes || []).map((x: any) => x.block_id), ...(op.retypes || []).map((x: any) => x.block_id),
          ...(op.inserts || []).map((x: any) => x.block.id), ...(op.deletes || []).map((x: any) => x.block_id),
          ...(op.moves || []).map((x: any) => x.block_id)];
        ids.forEach((id) => (c.held[id] = sig(id)));
        c.inflight = null;
        if (m.code === "forbidden") c.paused = true;
        setHeldIds(Object.keys(c.held).filter(isHeld));
        setMessage(m.code === "forbidden"
          ? "Your role does not allow editing here. Your change was NOT saved; the text is still shown so you can copy it."
          : "The server refused this change (" + (m.detail || m.code) + "). It was NOT saved. Your text is still here: fix that paragraph to send it again.");
        persist(); flush(); refreshStatus();
      } else if (m.type === "role_changed") {
        c.paused = false; c.held = {}; setHeldIds([]); setRoleStamp((n) => n + 1);
        setMessage(`Your role in this case is now ${String(m.role).replace("_", " ")}.`);
        if (m.role !== "invited_reviewer") flush();
        else c.paused = true;
        refreshStatus();
      } else if (m.type === "error" && m.code === "unauthenticated") {
        setStatus("error"); setMessage("You are signed out. Sign in again; unsent text is kept in this browser.");
      }
    };
    ws.onclose = () => {
      if (c.ws !== ws) return;                       // closing late must not take the new one offline
      c.connected = false;
      setPlaces([]);
      if (c.dead || c.forced) { refreshStatus(); return; }
      refreshStatus();
      c.reconn = setTimeout(connect, 1500);
    };
    ws.onerror = () => { try { ws.close(); } catch { /* */ } };
  };

  useEffect(() => {
    if (!branchId || !userId) return;
    const c = s.current;
    c.dead = false; c.forced = false; c.loaded = false; c.connected = false;
    c.local = []; c.base = {}; c.baseType = {}; c.baseOrder = []; c.inflight = null; c.held = {}; c.paused = false; c.place = null;
    setPlaces([]);
    setHeldIds([]); setRevoked(null); setMessage(""); setBlocks([]);
    const stored = localStorage.getItem(key);
    if (stored) {                                   // unsent work from an earlier offline period / reload
      try { const st: Store = JSON.parse(stored); c.local = st.local; c.base = st.base; c.baseType = st.baseType; c.baseOrder = st.baseOrder; c.inflight = st.inflight; c.loaded = true; setMessage("Restored your unsent changes from this browser. They will be sent when you are online."); render(); } catch { /* ignore */ }
    }
    connect();
    const warn = (e: BeforeUnloadEvent) => { if (!c.dead && dirty()) { e.preventDefault(); e.returnValue = ""; } };
    window.addEventListener("beforeunload", warn);
    return () => {
      window.removeEventListener("beforeunload", warn);
      clearTimeout(c.timer); c.timer = null; clearTimeout(c.reconn); clearTimeout(c.retry); c.since = 0;
      const ws = c.ws, stop = () => { c.dead = true; try { ws?.close(); } catch { /* */ } };
      if (c.connected && !c.dead && dirty()) { flush(); setTimeout(stop, 1500); }     // give the last words time to be confirmed
      else stop();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [branchId, userId]);

  // Send what is waiting. While a save is still unanswered nothing is re-sent: its reply triggers the next one.
  const saveNow = () => { const c = s.current; clearTimeout(c.timer); c.timer = null; c.since = 0; if (!c.inflight) flush(); };

  // ---- editing API used by the editor component
  // Typing is saved after a short pause, and at least every few seconds for someone who does not stop.
  // Adding, deleting, moving and restyling a paragraph are saved at once.
  const touch = (now = false) => {
    const c = s.current;
    setHeldIds((h) => h.filter((id) => isHeld(id))); persist(); render();
    setStatus(c.connected ? "saving" : "offline");
    if (now) { saveNow(); return; }
    clearTimeout(c.timer);
    c.since = c.since || Date.now();
    c.timer = setTimeout(saveNow, Math.max(0, Math.min(PAUSE_BEFORE_SAVE, c.since + LONGEST_WAIT - Date.now())));
  };
  const edit = useCallback((id: string, markup: string) => { const c = s.current; const b = c.local.find((x: Block) => x.id === id); if (b) { b.markup = markup; touch(); } }, [branchId]);
  const retype = useCallback((id: string, type: string, level = 0) => { const b = s.current.local.find((x: Block) => x.id === id); if (b) { b.type = type; b.level = level; touch(true); } }, [branchId]);
  const insertAfter = useCallback((id: string | null, type = "paragraph") => {
    const c = s.current; const nb: Block = { id: newBlockId(), type, level: type === "heading" ? 2 : 0, markup: "" };
    const i = id ? c.local.findIndex((x: Block) => x.id === id) : -1; c.local.splice(i + 1, 0, nb); touch(true); return nb.id;
  }, [branchId]);
  const remove = useCallback((id: string) => { const c = s.current; c.local = c.local.filter((x: Block) => x.id !== id); touch(true); }, [branchId]);
  const move = useCallback((id: string, dir: -1 | 1) => {
    const c = s.current; const i = c.local.findIndex((x: Block) => x.id === id); const j = i + dir;
    if (i < 0 || j < 0 || j >= c.local.length) return; [c.local[i], c.local[j]] = [c.local[j], c.local[i]]; touch(true);
  }, [branchId]);
  const moveTo = useCallback((id: string, targetId: string, after: boolean) => {
    const c = s.current; const next = placeBlock(c.local, id, targetId, after);
    if (next) { c.local = next; touch(true); }
  }, [branchId]);
  const setPlace = useCallback((blockId: string) => {
    const c = s.current;
    if (c.place === blockId) return;
    c.place = blockId;
    if (c.connected) send({ type: "focus", branch_id: branchId, block_id: blockId });
  }, [branchId]);
  const setOffline = useCallback((off: boolean) => {
    const c = s.current; c.forced = off; setForcedOffline(off);
    if (off) { try { c.ws?.close(); } catch { /* */ } c.connected = false; refreshStatus(); }
    else { c.dead = false; connect(); }
  }, [branchId]);
  const resubscribe = useCallback(() => send({ type: "subscribe", branch_id: branchId }), [branchId]);
  const unsentCount = () => { const c = s.current; return c.local.filter((b: Block) => c.base[b.id] === undefined || b.markup !== c.base[b.id]).length; };

  return { blocks, saveNow, places, setPlace, status, presence, conflicts, revoked, message, setMessage, revision, edit, retype, insertAfter, remove, move, moveTo, setOffline, forcedOffline, resubscribe, unsentCount, hasUnsent: dirty, roleStamp, heldIds, tick };
}
