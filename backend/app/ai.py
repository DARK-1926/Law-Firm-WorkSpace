"""One selected-text rewrite action with a DEMO provider (prepared replies, no keys/model).
The provider only decides WHAT text comes back and WHEN (demo_mode). Every safety rule below is generic:
state machine, attempt/generation token, duplicate reply ids, cancel, fresh permission check, selection
fingerprint (text must still be present), context snapshot, idempotent accept via the normal edit path."""
import json
import logging
import re
import secrets
import threading
from pathlib import Path

from . import blocks as B, clock, collab, crypto, db, gemini, instructions as IC, revisions as R, visibility as V
from .authz import AccessRevoked, Forbidden, NotFound, authorize, authorize_resource

DEMO_MODES = ("NORMAL", "DELAYED_RESULT", "DUPLICATE_RESULT", "CANCELLED", "RETRY_OLD_REPLY", "ACCESS_REMOVED", "CONTEXT_REMOVED", "FAILED")
TERMINAL = ("completed", "failed", "cancelled")
_REPLIES = json.loads((Path(__file__).parent / "demo_ai_replies.json").read_text(encoding="utf8"))


_inflight: set[str] = set()                # real-provider calls running in this process
log = logging.getLogger("ai")


class AIError(Exception):
    def __init__(self, msg, code="conflict"):
        super().__init__(msg); self.code = code


def service_allowed(conn, case_id, provider):
    row = conn.execute("SELECT allowed FROM case_ai_services WHERE case_id=? AND provider=?", (case_id, provider)).fetchone()
    if row is not None:
        return bool(row["allowed"])
    return provider == "demo"          # default: only the local demo provider may receive case data


def _event(conn, rid, text):
    conn.execute("INSERT INTO ai_events(request_id,ts,event) VALUES(?,?,?)", (rid, clock.now(), text))


def _context_rows(conn, case_id):
    return conn.execute("SELECT * FROM case_context WHERE case_id=? AND deleted_at IS NULL ORDER BY id", (case_id,)).fetchall()


def _ctx_snapshot(conn, case_id, document_id):
    told = {}                                  # instructions whose figure the client has changed since they were written
    for (i, _), u in IC.client_updates(conn, case_id, document_id).items():
        told[i] = max(told.get(i, 0), u["at"])
    return [{"id": r["id"], "version": r["version"], "source": r["source"], **({"client": told[r["id"]]} if r["id"] in told else {})}
            for r in conn.execute("SELECT id,version,source FROM case_context WHERE case_id=? AND deleted_at IS NULL ORDER BY id", (case_id,))]


def demo_rewrite(selection: str) -> str:
    for p in _REPLIES["prepared"]:
        if p["selection"] == selection:
            return p["proposed_text"]
    out = selection
    for a, b in _REPLIES["phrase_rules"]:
        out = out.replace(a, b)
    return out


def _find_selection(markup: str, sel_text: str):
    """Selection must still be present exactly once in the CURRENT block text (this is the 'input version' guard)."""
    needle = B.esc(sel_text)
    n = markup.count(needle)
    return markup.find(needle) if n == 1 else (-1 if n == 0 else -2)


def create_request(conn, user_id, branch_id, block_id, sel_start, sel_end, instruction, demo_mode="NORMAL", provider="demo", parent=None, quote=None):
    if demo_mode not in DEMO_MODES:
        raise AIError("Unknown demo mode", "bad_request")
    if not (instruction or "").strip():
        raise AIError("Write what the rewrite should do.", "bad_request")
    if provider == "gemini":
        if demo_mode != "NORMAL":
            raise AIError("Demo behaviours only work with the demo service.", "bad_request")
        if not gemini.configured():
            raise AIError("Gemini is not set up on this server (GEMINI_API_KEY is missing).", "bad_request")
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "ai_use", "branch", branch_id)
        authorize_resource(conn, user_id, "edit", "branch", branch_id)
        if not service_allowed(conn, g.case_id, provider):
            raise AIError("This AI service is not allowed to receive this case's information.", "forbidden")
        br = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
        blocks = R.load_blocks(conn, br["head_revision_id"])
        blk = next((b for b in blocks if b["id"] == block_id), None)
        if blk is None:
            raise NotFound()
        text = B.plain(blk["markup"])
        found = B.locate(text, sel_start, sel_end, quote)
        if found is None:
            raise AIError("Select some text first." if quote is None else "The words you selected have changed. Select them again.", "bad_request")
        sel_start, sel_end = found
        sel = text[sel_start:sel_end]
        if _find_selection(blk["markup"], sel) < 0:
            raise AIError("The selection cuts across formatting or repeats in the paragraph; select a plain sentence.", "bad_request")
        rid = db.new_id("ai")
        now = clock.now()
        conn.execute("""INSERT INTO ai_requests(id,case_id,document_id,branch_id,user_id,input_revision_id,block_id,sel_start,sel_end,sel_hash,sel_text_enc,
                        instruction,context_json,provider,demo_mode,state,attempt,generation_token,progress,parent_request_id,created_at,updated_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (rid, g.case_id, br["document_id"], branch_id, user_id, br["head_revision_id"], block_id, sel_start, sel_end, B.text_hash(sel),
                      crypto.seal(conn, g.case_id, sel.encode("utf8")), instruction[:1000], json.dumps(_ctx_snapshot(conn, g.case_id, br["document_id"])), provider,
                      demo_mode, "queued", 1, secrets.token_hex(8), 5, parent, now, now))
        _event(conn, rid, "queued (attempt 1)")
        db.audit(conn, user_id, g.case_id, "ai.request", "ai_request", rid, br["head_revision_id"], provider=provider, mode=demo_mode, sel_len=len(sel))
        _start_provider(conn, rid)
    return rid


def _start_provider(conn, rid):
    """Hand the request to the (demo) provider. Inside caller's tx. Sends ONLY selection + instruction + this case's context."""
    r = conn.execute("SELECT * FROM ai_requests WHERE id=?", (rid,)).fetchone()
    sel = crypto.unseal(conn, r["case_id"], r["sel_text_enc"]).decode("utf8")
    ctx_n = len(json.loads(r["context_json"]))
    conn.execute("UPDATE ai_requests SET state='queued', progress=5, updated_at=? WHERE id=?", (clock.now(), rid))
    if r["provider"] == "gemini":          # the call happens outside this transaction, in run_gemini
        _event(conn, rid, f"waiting for Google Gemini (attempt {r['attempt']}; sends the selection, the instruction and {ctx_n} case instruction(s))")
        return
    _event(conn, rid, f"waiting for '{r['provider']}' (attempt {r['attempt']}; selection, instruction and {ctx_n} context item(s); the demo reads only the selection)")
    mode, attempt = r["demo_mode"], r["attempt"]
    def pend(kind, text=None, held=0, reply_id=None):
        conn.execute("INSERT INTO ai_pending_replies(id,request_id,attempt,generation_token,reply_id,kind,text_enc,held) VALUES(?,?,?,?,?,?,?,?)",
                     (db.new_id("pr"), rid, attempt, r["generation_token"], reply_id or db.new_id("rp"), kind,
                      crypto.seal(conn, r["case_id"], text.encode("utf8")) if text is not None else None, held))
    text = demo_rewrite(sel)
    if mode == "FAILED" and attempt == 1:
        pend("error")
    elif mode == "DUPLICATE_RESULT":
        rp = db.new_id("rp"); pend("ok", text, 0, rp); pend("ok", text, 0, rp)
    elif mode in ("DELAYED_RESULT", "CANCELLED", "RETRY_OLD_REPLY", "ACCESS_REMOVED", "CONTEXT_REMOVED") and attempt == 1:
        pend("ok", text, 1)             # held: delivered later from the demo control
    else:
        pend("ok", text, 0)


def run_gemini(rid):
    """Call the real model for a running request. The reply goes through the same gate as every other reply,
    so a cancelled, retried or no-longer-permitted request discards it."""
    conn = db.connect()
    try:
        with db.tx(conn):
            r = conn.execute("SELECT * FROM ai_requests WHERE id=?", (rid,)).fetchone()
            if not r or r["state"] != "running":
                return
            try:                           # nothing leaves this computer unless it is still allowed NOW
                authorize_resource(conn, r["user_id"], "ai_use", "ai_request", rid)
                authorize_resource(conn, r["user_id"], "edit", "ai_request", rid)
                allowed = service_allowed(conn, r["case_id"], "gemini")
            except (NotFound, Forbidden, AccessRevoked):
                allowed = False
            if allowed:
                sel = crypto.unseal(conn, r["case_id"], r["sel_text_enc"]).decode("utf8")
                ids = {c["id"] for c in json.loads(r["context_json"])}
                context = IC.for_ai(conn, r["case_id"], [c for c in _context_rows(conn, r["case_id"]) if c["id"] in ids], r["document_id"])
        kind, text = "error", None
        if allowed:
            try:
                kind, text = "ok", gemini.rewrite(sel, r["instruction"], context)
            except Exception as e:         # the type only: never the request, the key or case text
                log.warning("gemini call failed: %s", type(e).__name__)
        handle_provider_reply(conn, rid, r["attempt"], r["generation_token"], db.new_id("rp"), kind, text)
    finally:
        conn.close()
        _inflight.discard(rid)


def tick(conn):
    """One turn of the background worker: answer what was already running, then start what is queued."""
    # a real call that was running when the server stopped will never answer: say so, so it can be retried
    for r in conn.execute("SELECT * FROM ai_requests WHERE state='running' AND provider='gemini'").fetchall():
        if r["id"] not in _inflight:
            handle_provider_reply(conn, r["id"], r["attempt"], r["generation_token"], db.new_id("rp"), "error", None)
    queued = [r["id"] for r in conn.execute("SELECT id FROM ai_requests WHERE state='queued'")]
    deliver_pending(conn, skip=queued)
    for rid in queued:
        with db.tx(conn):
            if conn.execute("UPDATE ai_requests SET state='running', progress=40, updated_at=? WHERE id=? AND state='queued'", (clock.now(), rid)).rowcount:
                _event(conn, rid, "running")
        if conn.execute("SELECT 1 FROM ai_requests WHERE id=? AND state='running' AND provider='gemini'", (rid,)).fetchone():
            _inflight.add(rid)
            threading.Thread(target=run_gemini, args=(rid,), daemon=True).start()


def deliver_pending(conn, request_id=None, include_held=False, skip=()):
    """Demo provider 'network': delivers prepared replies. Returns number delivered."""
    q = "SELECT * FROM ai_pending_replies WHERE delivered_at IS NULL" + ("" if include_held else " AND held=0")
    args = ()
    if request_id:
        q += " AND request_id=?"; args = (request_id,)
    n = 0
    for p in conn.execute(q + " ORDER BY rowid", args).fetchall():
        if p["request_id"] in skip:
            continue
        with db.tx(conn):
            conn.execute("UPDATE ai_pending_replies SET delivered_at=? WHERE id=?", (clock.now(), p["id"]))
            case = conn.execute("SELECT case_id FROM ai_requests WHERE id=?", (p["request_id"],)).fetchone()
            text = crypto.unseal(conn, case["case_id"], p["text_enc"]).decode("utf8") if p["text_enc"] else None
            handle_provider_reply(conn, p["request_id"], p["attempt"], p["generation_token"], p["reply_id"], p["kind"], text, in_tx=True)
        n += 1
    return n


def handle_provider_reply(conn, request_id, attempt, token, reply_id, kind, text, in_tx=False):
    """The generic gate for EVERY reply, however late or repeated. Returns a short status string."""
    import contextlib
    with (contextlib.nullcontext() if in_tx else db.tx(conn)):
        r = conn.execute("SELECT * FROM ai_requests WHERE id=?", (request_id,)).fetchone()
        if not r:
            return "ignored: unknown request"
        if r["state"] in TERMINAL:
            _event(conn, request_id, f"late reply ignored: request is {r['state']}")
            return "ignored: " + r["state"]
        if attempt != r["attempt"] or token != r["generation_token"]:
            _event(conn, request_id, f"reply for attempt {attempt} ignored: current attempt is {r['attempt']}")
            return "ignored: old attempt"
        if conn.execute("SELECT 1 FROM ai_proposals WHERE reply_id=?", (reply_id,)).fetchone() or r["state"] == "waiting_for_review":
            _event(conn, request_id, "duplicate reply ignored")
            return "ignored: duplicate"
        try:                                   # fresh permission check at delivery time
            authorize_resource(conn, r["user_id"], "ai_use", "ai_request", request_id)
            authorize_resource(conn, r["user_id"], "edit", "ai_request", request_id)
            if not service_allowed(conn, r["case_id"], r["provider"]):
                raise Forbidden()
        except (NotFound, Forbidden, AccessRevoked):
            conn.execute("UPDATE ai_requests SET state='failed', outcome='blocked', message=?, updated_at=?, generation_token=? WHERE id=?",
                         ("Blocked: the requester no longer has access (or the service is not allowed). The reply was discarded.", clock.now(), secrets.token_hex(8), request_id))
            _event(conn, request_id, "reply blocked: permission check failed; reply discarded")
            db.audit(conn, r["user_id"], r["case_id"], "ai.reply_blocked", "ai_request", request_id)
            return "blocked"
        if kind == "error":
            conn.execute("UPDATE ai_requests SET state='failed', message=?, progress=0, updated_at=? WHERE id=?",
                         ("The AI service returned an error. Your draft is unchanged. You can retry.", clock.now(), request_id))
            _event(conn, request_id, "provider error")
            return "failed"
        conn.execute("INSERT INTO ai_proposals(id,request_id,attempt,reply_id,text_enc,created_at) VALUES(?,?,?,?,?,?)",
                     (db.new_id("pp"), request_id, attempt, reply_id, crypto.seal(conn, r["case_id"], (text or "").encode("utf8")), clock.now()))
        conn.execute("UPDATE ai_requests SET state='waiting_for_review', progress=100, updated_at=? WHERE id=?", (clock.now(), request_id))
        _event(conn, request_id, "proposal received; waiting for review")
        db.audit(conn, r["user_id"], r["case_id"], "ai.reply", "ai_request", request_id, None, attempt=attempt, len=len(text or ""))
        return "stored"


def _apply_check(conn, r, proposal_text):
    """-> (ok, code, message, new_markup, old_markup). Re-reads CURRENT state."""
    ctx_then = json.loads(r["context_json"])
    ctx_now = _ctx_snapshot(conn, r["case_id"], r["document_id"])
    if [(c["id"], c["version"], c.get("client")) for c in ctx_then] != [(c["id"], c["version"], c.get("client")) for c in ctx_now]:
        gone = {c["id"] for c in ctx_then} - {c["id"] for c in ctx_now}
        return False, "context_changed", ("Case instructions used for this request were " + ("deleted" if gone else "corrected") +
                                           " after it started. Request a fresh proposal; the old one is not applied."), None, None
    br = conn.execute("SELECT * FROM branches WHERE id=?", (r["branch_id"],)).fetchone()
    blocks = R.load_blocks(conn, br["head_revision_id"])
    blk = next((b for b in blocks if b["id"] == r["block_id"]), None)
    if blk is None:
        return False, "stale", "The paragraph this proposal was written for no longer exists on the branch.", None, None
    sel = crypto.unseal(conn, r["case_id"], r["sel_text_enc"]).decode("utf8")
    pos = _find_selection(blk["markup"], sel)
    if pos < 0:
        return False, "stale", "The selected text was edited after this request started, so the proposal is out of date and was NOT applied. Request a fresh proposal on the current text.", None, blk["markup"]
    then = next((b for b in R.load_blocks(conn, r["input_revision_id"]) if b["id"] == r["block_id"]), None)
    if then is not None:
        old_text, new_text, words = B.plain(then["markup"]), B.plain(blk["markup"]), B.plain(B.esc(sel))
        at = old_text.find(words)
        now = {s for _, _, s in B.sentences(new_text)}
        if at >= 0 and any(s not in now for a, b, s in B.sentences(old_text) if a < at + len(words) and b > at):
            return False, "stale", "The sentence you selected from was edited after this request started, so the proposal is out of date and was NOT applied. Request a fresh proposal on the current text.", None, blk["markup"]
    if proposal_text == sel:
        return False, "no_change", "The assistant suggested no change.", None, blk["markup"]
    new = blk["markup"][:pos] + B.esc(proposal_text) + blk["markup"][pos + len(B.esc(sel)):]
    if not B.balanced(new):
        return False, "stale", "The proposal cannot be applied safely to the current formatting.", None, blk["markup"]
    return True, "ok", "", new, blk["markup"]


def get_request(conn, user_id, request_id):
    g = authorize_resource(conn, user_id, "ai_use", "ai_request", request_id)
    r = conn.execute("SELECT * FROM ai_requests WHERE id=?", (request_id,)).fetchone()
    sel = crypto.unseal(conn, g.case_id, r["sel_text_enc"]).decode("utf8")
    prop = conn.execute("SELECT * FROM ai_proposals WHERE request_id=? ORDER BY created_at DESC LIMIT 1", (request_id,)).fetchone()
    out = {"id": r["id"], "state": r["state"], "outcome": r["outcome"], "attempt": r["attempt"], "progress": r["progress"], "message": r["message"],
           "demo_mode": r["demo_mode"], "provider": r["provider"], "instruction": r["instruction"], "selection": sel, "block_id": r["block_id"],
           "input_revision_id": r["input_revision_id"], "branch_id": r["branch_id"], "context": json.loads(r["context_json"]), "feedback": r["feedback"],
           "events": [dict(ts=e["ts"], event=e["event"]) for e in conn.execute("SELECT * FROM ai_events WHERE request_id=? ORDER BY id", (request_id,))],
           "proposal": None, "held_replies": conn.execute("SELECT COUNT(*) c FROM ai_pending_replies WHERE request_id=? AND delivered_at IS NULL", (request_id,)).fetchone()["c"]}
    if prop and r["state"] in ("waiting_for_review", "completed"):
        text = crypto.unseal(conn, g.case_id, prop["text_enc"]).decode("utf8")
        ok, code, msg, _, _ = _apply_check(conn, r, text) if prop["state"] == "pending" else (True, prop["state"], "", None, None)
        out["proposal"] = {"id": prop["id"], "text": text, "state": prop["state"], "can_apply": ok, "check_code": code, "check_message": msg}
    return out


def accept(conn, user_id, request_id):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "ai_use", "ai_request", request_id)
        authorize_resource(conn, user_id, "edit", "ai_request", request_id)
        r = conn.execute("SELECT * FROM ai_requests WHERE id=?", (request_id,)).fetchone()
        prop = conn.execute("SELECT * FROM ai_proposals WHERE request_id=? AND attempt=? ORDER BY created_at DESC LIMIT 1", (request_id, r["attempt"])).fetchone()
        if prop and prop["state"] == "accepted":
            return {"duplicate": True, "revision_id": prop["accepted_revision_id"]}      # same proposal never applies twice
        if r["state"] != "waiting_for_review" or not prop or prop["state"] != "pending":
            raise AIError(f"Nothing to accept: request is {r['state']}.")
        text = crypto.unseal(conn, g.case_id, prop["text_enc"]).decode("utf8")
        ok, code, msg, new_markup, old_markup = _apply_check(conn, r, text)
        if not ok:
            if code == "stale":      # record the outcome (return, not raise, so the transaction commits)
                conn.execute("UPDATE ai_proposals SET state='stale' WHERE id=?", (prop["id"],))
                conn.execute("UPDATE ai_requests SET state='completed', outcome='stale', message=?, updated_at=? WHERE id=?", (msg, clock.now(), request_id))
                _event(conn, request_id, "proposal rejected as stale; draft unchanged")
                db.audit(conn, user_id, g.case_id, "ai.stale_rejected", "ai_request", request_id)
                return {"error": msg, "code": code}
            raise AIError(msg, code)
        res = collab.apply_op(conn, user_id, r["branch_id"], {"op_id": f"ai:{prop['id']}",
                              "changes": [{"block_id": r["block_id"], "base": old_markup, "new": new_markup}]}, in_tx=True, kind="ai", note="AI rewrite accepted")
        conn.execute("UPDATE ai_proposals SET state='accepted', accepted_revision_id=?, old_text_enc=? WHERE id=?",
                     (res["revision_id"], crypto.seal_json(conn, g.case_id, {"old": old_markup, "new": new_markup}), prop["id"]))
        conn.execute("UPDATE ai_requests SET state='completed', outcome='accepted', updated_at=? WHERE id=?", (clock.now(), request_id))
        _event(conn, request_id, "accepted -> normal revision created")
        db.audit(conn, user_id, g.case_id, "ai.accept", "ai_request", request_id, res["revision_id"], proposal=prop["id"])
        return {"duplicate": False, "revision_id": res["revision_id"]}


def reject(conn, user_id, request_id):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "ai_use", "ai_request", request_id)
        r = conn.execute("SELECT * FROM ai_requests WHERE id=?", (request_id,)).fetchone()
        if r["state"] != "waiting_for_review":
            raise AIError(f"Nothing to reject: request is {r['state']}.")
        conn.execute("UPDATE ai_proposals SET state='rejected' WHERE request_id=? AND state='pending'", (request_id,))
        conn.execute("UPDATE ai_requests SET state='completed', outcome='rejected', updated_at=? WHERE id=?", (clock.now(), request_id))
        _event(conn, request_id, "rejected by user")
        db.audit(conn, user_id, g.case_id, "ai.reject", "ai_request", request_id)


def undo(conn, user_id, request_id):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "ai_use", "ai_request", request_id)
        authorize_resource(conn, user_id, "edit", "ai_request", request_id)
        r = conn.execute("SELECT * FROM ai_requests WHERE id=?", (request_id,)).fetchone()
        prop = conn.execute("SELECT * FROM ai_proposals WHERE request_id=? AND state IN('accepted','undone') ORDER BY created_at DESC LIMIT 1", (request_id,)).fetchone()
        if not prop:
            raise AIError("Nothing to undo.")
        if prop["state"] == "undone":
            return {"duplicate": True, "revision_id": prop["undo_revision_id"]}
        d = crypto.unseal_json(conn, g.case_id, prop["old_text_enc"])
        br = conn.execute("SELECT * FROM branches WHERE id=?", (r["branch_id"],)).fetchone()
        blk = next((b for b in R.load_blocks(conn, br["head_revision_id"]) if b["id"] == r["block_id"]), None)
        if blk is None or blk["markup"] != d["new"]:
            raise AIError("The paragraph was edited after the AI change, so undo would overwrite newer text. Edit manually or use version history.", "conflict")
        res = collab.apply_op(conn, user_id, r["branch_id"], {"op_id": f"aiundo:{prop['id']}",
                              "changes": [{"block_id": r["block_id"], "base": d["new"], "new": d["old"]}]}, in_tx=True, kind="ai", note="Undo AI rewrite")
        conn.execute("UPDATE ai_proposals SET state='undone', undo_revision_id=? WHERE id=?", (res["revision_id"], prop["id"]))
        _event(conn, request_id, "undone")
        db.audit(conn, user_id, g.case_id, "ai.undo", "ai_request", request_id, res["revision_id"])
        return {"duplicate": False, "revision_id": res["revision_id"]}


def cancel(conn, user_id, request_id):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "ai_use", "ai_request", request_id)
        r = conn.execute("SELECT * FROM ai_requests WHERE id=?", (request_id,)).fetchone()
        if r["state"] in TERMINAL:
            return {"state": r["state"]}
        conn.execute("UPDATE ai_requests SET state='cancelled', outcome=NULL, message='Cancelled by user. Any later reply is ignored.', generation_token=?, updated_at=? WHERE id=?",
                     (secrets.token_hex(8), clock.now(), request_id))
        conn.execute("UPDATE ai_proposals SET state='rejected' WHERE request_id=? AND state='pending'", (request_id,))
        _event(conn, request_id, "cancelled")
        db.audit(conn, user_id, g.case_id, "ai.cancel", "ai_request", request_id)
    return {"state": "cancelled"}


def retry(conn, user_id, request_id):
    """New attempt with a NEW generation token, re-based on the current head. Replies of older attempts never match."""
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "ai_use", "ai_request", request_id)
        authorize_resource(conn, user_id, "edit", "ai_request", request_id)
        r = conn.execute("SELECT * FROM ai_requests WHERE id=?", (request_id,)).fetchone()
        if r["state"] not in ("failed", "cancelled"):
            raise AIError(f"Only failed or cancelled requests can be retried (this one is {r['state']}).")
        br = conn.execute("SELECT * FROM branches WHERE id=?", (r["branch_id"],)).fetchone()
        blk = next((b for b in R.load_blocks(conn, br["head_revision_id"]) if b["id"] == r["block_id"]), None)
        sel = crypto.unseal(conn, g.case_id, r["sel_text_enc"]).decode("utf8")
        if blk is None or _find_selection(blk["markup"], sel) < 0:
            raise AIError("The selected text changed. Start a new request on the current text.", "stale")
        conn.execute("UPDATE ai_requests SET attempt=attempt+1, generation_token=?, state='queued', outcome=NULL, message=NULL, progress=5, input_revision_id=?, context_json=?, updated_at=? WHERE id=?",
                     (secrets.token_hex(8), br["head_revision_id"], json.dumps(_ctx_snapshot(conn, g.case_id, r["document_id"])), clock.now(), request_id))
        _event(conn, request_id, "retry requested")
        _start_provider(conn, request_id)
        db.audit(conn, user_id, g.case_id, "ai.retry", "ai_request", request_id)


def rerun_on_current(conn, user_id, request_id):
    """After a stale outcome: new request for the sentence now at the same place in the paragraph."""
    r = conn.execute("SELECT * FROM ai_requests WHERE id=?", (request_id,)).fetchone()
    g = authorize_resource(conn, user_id, "ai_use", "ai_request", request_id)
    br = conn.execute("SELECT * FROM branches WHERE id=?", (r["branch_id"],)).fetchone()
    blk = next((b for b in R.load_blocks(conn, br["head_revision_id"]) if b["id"] == r["block_id"]), None)
    if blk is None:
        raise AIError("That paragraph no longer exists.", "stale")
    text = B.plain(blk["markup"])
    sents = B.sentences(text)
    pick = next((s for s in sents if s[0] <= r["sel_start"] < s[1]), sents[0] if sents else None)
    if not pick:
        raise AIError("Nothing to rewrite.", "stale")
    return create_request(conn, user_id, r["branch_id"], r["block_id"], pick[0], pick[1], r["instruction"], "NORMAL", r["provider"], parent=request_id)


def set_feedback(conn, user_id, request_id, text):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "ai_use", "ai_request", request_id)
        conn.execute("UPDATE ai_requests SET feedback=? WHERE id=?", (text[:500], request_id))
        db.audit(conn, user_id, g.case_id, "ai.feedback", "ai_request", request_id)


# ---- case context (instructions + their sources)
def add_context(conn, user_id, case_id, text, source):
    with db.tx(conn):
        authorize(conn, user_id, "manage_context", case_id)
        cid = db.new_id("cx")
        conn.execute("INSERT INTO case_context(id,case_id,text,source,created_by) VALUES(?,?,?,?,?)", (cid, case_id, text[:2000], source[:200], user_id))
        db.audit(conn, user_id, case_id, "context.add", "context", cid)
    return cid


def update_context(conn, user_id, context_id, text, source=None):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "manage_context", "context", context_id)
        conn.execute("UPDATE case_context SET text=?, source=COALESCE(?,source), version=version+1 WHERE id=? AND deleted_at IS NULL", (text[:2000], source, context_id))
        db.audit(conn, user_id, g.case_id, "context.update", "context", context_id)


def delete_context(conn, user_id, context_id):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "manage_context", "context", context_id)
        conn.execute("UPDATE case_context SET deleted_at=? WHERE id=?", (clock.now(), context_id))
        db.audit(conn, user_id, g.case_id, "context.delete", "context", context_id)


def list_context(conn, user_id, case_id):
    if not V.sees_internal(authorize(conn, user_id, "read", case_id).role):    # the client's instructions are the firm's business
        return []
    updated = IC.all_updates(conn, case_id)
    return [dict(id=r["id"], text=r["text"], source=r["source"], version=r["version"],
                 client_updates=[{"kind": k, "value": u["value"], "at": u["at"]} for (i, k, _), u in updated.items() if i == r["id"]])
            for r in conn.execute("SELECT * FROM case_context WHERE case_id=? AND deleted_at IS NULL ORDER BY id", (case_id,))]


def set_service(conn, user_id, case_id, provider, allowed):
    with db.tx(conn):
        authorize(conn, user_id, "manage_members", case_id)      # partner only
        conn.execute("INSERT INTO case_ai_services(case_id,provider,allowed) VALUES(?,?,?) ON CONFLICT(case_id,provider) DO UPDATE SET allowed=excluded.allowed", (case_id, provider, 1 if allowed else 0))
        db.audit(conn, user_id, case_id, "ai.service_policy", "case", case_id, None, provider=provider, allowed=bool(allowed))


def list_requests(conn, user_id, branch_id):
    """Newest first, so a proposal is still reachable after switching panels, reloading, or by another editor."""
    authorize_resource(conn, user_id, "ai_use", "branch", branch_id)
    rows = conn.execute("SELECT r.id,r.state,r.outcome,r.created_at,u.name FROM ai_requests r JOIN users u ON u.id=r.user_id "
                        "WHERE r.branch_id=? ORDER BY r.created_at DESC LIMIT 8", (branch_id,)).fetchall()
    return [dict(id=r["id"], state=r["state"], outcome=r["outcome"], by=r["name"], created_at=r["created_at"]) for r in rows]
