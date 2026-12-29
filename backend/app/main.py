"""FastAPI app: thin routes. Every route reaches authorize()/authorize_resource() (directly or via the module it calls)."""
import asyncio
import logging
import os
import re
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import ai, auth, authz, blocks as B, clock, collab, comments as C, config, crypto, db, files as F, findings, members, reviews as RV, revisions as R, gemini, tasks as T, visibility as V, for_you as FY, instructions as IC, story as ST, client_questions as CQ
from .hub import hub

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("workspace")   # ids/status only, never document text

app = FastAPI(title="Legal workspace prototype")
app.add_middleware(CORSMiddleware, allow_origins=config.ALLOWED_ORIGINS, allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def no_store(request, call_next):
    """Private text must not sit in a browser or proxy cache, so no API answer is stored."""
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


async def _ai_loop():
    while True:
        await asyncio.sleep(0.6)
        try:
            conn = db.connect()
            try:
                ai.tick(conn)              # only non-held (automatic) demo replies
            finally:
                conn.close()
        except Exception:
            log.exception("ai loop")


@app.on_event("startup")
async def _startup():
    hub.loop = asyncio.get_running_loop()
    conn = db.connect()
    try:
        if not conn.execute("SELECT name FROM sqlite_master WHERE name='users'").fetchone():
            db.init_db(conn)
        else:
            db.upgrade(conn)
    finally:
        conn.close()
    if not os.environ.get("NO_AI_LOOP"):
        asyncio.create_task(_ai_loop())


# ------------------------------------------------------------------ errors
def _err(status, detail, code):
    return JSONResponse({"detail": detail, "code": code}, status)


@app.exception_handler(authz.NotFound)
async def _nf(r, e): return _err(404, "Not found", "not_found")
@app.exception_handler(authz.Forbidden)
async def _fb(r, e): return _err(403, "Your role does not allow this action.", "forbidden")
@app.exception_handler(authz.AccessRevoked)
async def _ar(r, e): return _err(403, "Your access to this case was removed.", "access_revoked")
@app.exception_handler(RV.Conflict409)
async def _c409(r, e): return _err(409, str(e), "conflict")
@app.exception_handler(CQ.Conflict)
async def _cqc(r, e): return _err(409, str(e), "conflict")
@app.exception_handler(collab.ConflictStale)
async def _cstale(r, e): return _err(409, str(e), "conflict_changed_again")
@app.exception_handler(ValueError)
async def _val(r, e): return _err(400, str(e), "bad_request")
@app.exception_handler(collab.BadOp)
async def _bad(r, e): return _err(400, str(e), "bad_request")
@app.exception_handler(F.BadUpload)
async def _bu(r, e): return _err(400, str(e), "bad_upload")
@app.exception_handler(members.InviteInvalid)
async def _ii(r, e): return _err(400, str(e), "invite_invalid")
@app.exception_handler(ai.AIError)
async def _ae(r, e): return _err({"forbidden": 403, "bad_request": 400}.get(e.code, 409), str(e), e.code)
@app.exception_handler(auth.LoginFailed)
async def _lf(r, e): return _err(401, "Wrong username or password.", "login_failed")
@app.exception_handler(auth.TooMany)
async def _tm(r, e): return _err(429, "Too many attempts. Wait a few minutes.", "rate_limited")
@app.exception_handler(R.NoCleanBase)
async def _ncb(r, e): return _err(409, str(e), "no_clean_base")


# ------------------------------------------------------------------ deps
def get_conn():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


CLIENT_ROUTES = re.compile(r"/api/(me|logout|client/questions(/[^/]+/answer)?)")


def me(request: Request, conn=Depends(get_conn)):
    h = request.headers.get("authorization", "")
    token = h[7:] if h.lower().startswith("bearer ") else None
    u = auth.user_from_token(conn, token)
    if not u:
        raise HTTPException(401, "Not signed in")
    # A client may use these routes and no other: refused here, before any route runs.
    if authz.is_client(conn, u["id"]) and not CLIENT_ROUTES.fullmatch(request.url.path):
        raise authz.NotFound()
    return u["id"]


class LoginIn(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def login(b: LoginIn, conn=Depends(get_conn)):
    token, user = auth.login(conn, b.username, b.password)
    return {"token": token, "user": user}


@app.post("/api/logout")
def logout(request: Request, conn=Depends(get_conn), uid=Depends(me)):
    token = request.headers["authorization"][7:]
    auth.logout(conn, token)
    hub.close_token_threadsafe(token)
    return {"ok": True}


@app.get("/api/me")
def whoami(conn=Depends(get_conn), uid=Depends(me)):
    u = conn.execute("SELECT id,name,username,firm_id FROM users WHERE id=?", (uid,)).fetchone()
    firm = conn.execute("SELECT name FROM firms WHERE id=?", (u["firm_id"],)).fetchone()
    cases = []
    for cid in authz.allowed_case_ids(conn, uid):
        c = conn.execute("SELECT c.id,c.name,c.code,cl.name client, f.name firm FROM cases c JOIN clients cl ON cl.id=c.client_id JOIN firms f ON f.id=c.firm_id WHERE c.id=?", (cid,)).fetchone()
        cases.append({**dict(c), "role": authz.authorize(conn, uid, "read", cid).role})
    return {"user": dict(u), "firm": firm["name"], "cases": cases, "is_client": authz.is_client(conn, uid)}


# ------------------------------------------------------------------ case overview
# looked up when the page is shown, so names never enter the audit log itself
_ACTIVITY_NAMES = {
    "file": "SELECT name FROM files WHERE id=?",
    "folder": "SELECT name FROM folders WHERE id=?",
    "document": "SELECT title FROM documents WHERE id=?",
    "branch": "SELECT d.title || ' (' || b.name || ')' FROM branches b JOIN documents d ON d.id=b.document_id WHERE b.id=?",
    "review": "SELECT title FROM review_requests WHERE id=?",
    "user": "SELECT name FROM users WHERE id=?",
    "file_version": "SELECT f.name FROM file_versions v JOIN files f ON f.id=v.file_id WHERE v.id=?",
}


def _activity_name(conn, kind, target_id):
    row = conn.execute(_ACTIVITY_NAMES[kind], (target_id,)).fetchone() if kind in _ACTIVITY_NAMES else None
    return row[0] if row else None


@app.get("/api/cases/{case_id}")
def case_overview(case_id: str, conn=Depends(get_conn), uid=Depends(me)):
    g = authz.authorize(conn, uid, "read", case_id)
    c = conn.execute("SELECT c.*, cl.name client, f.name firm FROM cases c JOIN clients cl ON cl.id=c.client_id JOIN firms f ON f.id=c.firm_id WHERE c.id=?", (case_id,)).fetchone()
    tree = F.list_case_tree(conn, uid, case_id)
    docs = []
    for d in conn.execute("SELECT * FROM documents WHERE case_id=? ORDER BY title", (case_id,)):
        brs = [dict(id=b["id"], name=b["name"], head=b["head_revision_id"]) for b in conn.execute("SELECT * FROM branches WHERE document_id=? ORDER BY created_at", (d["id"],))]
        docs.append({"id": d["id"], "title": d["title"], "file_id": d["file_id"], "branches": brs})
    reviews = [dict(id=r["id"], title=r["title"], state=r["state"], document_id=r["document_id"], source_branch_id=r["source_branch_id"], target_branch_id=r["target_branch_id"]) for r in conn.execute("SELECT * FROM review_requests WHERE case_id=? ORDER BY created_at DESC", (case_id,))]
    act = []
    flags = V.comment_flags(conn, case_id)
    for a in conn.execute("SELECT * FROM audit_log WHERE case_id=? ORDER BY id DESC LIMIT 2000", (case_id,)):
        detail = V.activity_row(conn, case_id, g.role, a, flags)
        if detail is None:
            continue
        who = conn.execute("SELECT name FROM users WHERE id=?", (a["actor_id"],)).fetchone()
        act.append(dict(ts=a["ts"], action=a["action"], actor=who["name"] if who else "system", target=a["target_type"], revision=a["revision_id"], detail=detail,
                        name=_activity_name(conn, a["target_type"], a["target_id"])))
    return {"ai_gemini": {"configured": gemini.configured(), "allowed": ai.service_allowed(conn, case_id, "gemini")},
            "case": {"id": c["id"], "name": c["name"], "code": c["code"], "client": c["client"], "firm": c["firm"]}, "role": g.role,
            "tree": tree, "documents": docs, "team": members.team(conn, uid, case_id), "reviews": reviews, "activity": act,
            "context": ai.list_context(conn, uid, case_id),
            "tasks": T.listing(conn, uid, case_id), "working_now": hub.working_in(conn, case_id),
            "for_you": FY.listing(conn, uid, case_id, g.role)}


class TaskIn(BaseModel):
    title: str
    assignee_id: str
    due_date: str | None = None
    branch_id: str | None = None


class TaskChange(BaseModel):
    done: bool | None = None
    assignee_id: str | None = None
    due_date: str | None = None


@app.post("/api/cases/{case_id}/tasks")
def task_add(case_id: str, b: TaskIn, conn=Depends(get_conn), uid=Depends(me)):
    return {"id": T.create(conn, uid, case_id, b.title, b.assignee_id, b.due_date, b.branch_id)}


@app.patch("/api/tasks/{task_id}")
def task_change(task_id: str, b: TaskChange, conn=Depends(get_conn), uid=Depends(me)):
    T.update(conn, uid, task_id, b.done, b.assignee_id, b.due_date)
    return {"ok": True}


@app.delete("/api/tasks/{task_id}")
def task_remove(task_id: str, conn=Depends(get_conn), uid=Depends(me)):
    T.delete(conn, uid, task_id)
    return {"ok": True}


@app.get("/api/cases/{case_id}/team")
def team(case_id: str, conn=Depends(get_conn), uid=Depends(me)):
    return members.team(conn, uid, case_id)


class InviteIn(BaseModel):
    email: str
    role: str


@app.post("/api/cases/{case_id}/invitations")
def invite(case_id: str, b: InviteIn, conn=Depends(get_conn), uid=Depends(me)):
    iid, token = members.create_invitation(conn, uid, case_id, b.email, b.role)
    return {"id": iid, "token": token, "note": "Shown once. Give this token to the invitee; it works once and expires."}


@app.get("/api/cases/{case_id}/invitations")
def invitations(case_id: str, conn=Depends(get_conn), uid=Depends(me)):
    return members.pending_invitations(conn, uid, case_id)


@app.delete("/api/invitations/{invitation_id}")
def cancel_invite(invitation_id: str, conn=Depends(get_conn), uid=Depends(me)):
    members.cancel_invitation(conn, uid, invitation_id)
    return {"ok": True}


class TokenIn(BaseModel):
    token: str


@app.post("/api/invitations/accept")
def accept_inv(b: TokenIn, conn=Depends(get_conn), uid=Depends(me)):
    return {"case_id": members.accept_invitation(conn, uid, b.token)}


class RoleIn(BaseModel):
    role: str


@app.patch("/api/cases/{case_id}/members/{user_id}")
def set_role(case_id: str, user_id: str, b: RoleIn, conn=Depends(get_conn), uid=Depends(me)):
    members.change_role(conn, uid, case_id, user_id, b.role)
    hub.kick_threadsafe(user_id, case_id)
    return {"ok": True}


@app.delete("/api/cases/{case_id}/members/{user_id}")
def remove_member(case_id: str, user_id: str, conn=Depends(get_conn), uid=Depends(me)):
    members.remove_member(conn, uid, case_id, user_id)
    hub.kick_threadsafe(user_id, case_id)
    return {"ok": True}


# ------------------------------------------------------------------ files
class FolderIn(BaseModel):
    name: str
    parent_id: str | None = None


@app.post("/api/cases/{case_id}/folders")
def new_folder(case_id: str, b: FolderIn, conn=Depends(get_conn), uid=Depends(me)):
    return {"id": F.create_folder(conn, uid, case_id, b.parent_id, b.name)}


@app.post("/api/cases/{case_id}/files")
async def upload(case_id: str, file: UploadFile = File(...), folder_id: str | None = Form(None), review_source: bool = Form(False),
                 conn=Depends(get_conn), uid=Depends(me)):
    authz.authorize(conn, uid, "upload", case_id)           # check before the file is processed or stored
    data = await file.read(config.MAX_UPLOAD_BYTES + 1)
    fid, vid, warnings = F.upload_file(conn, uid, case_id, folder_id or None, file.filename or "", data, review_source=review_source)
    return {"file_id": fid, "version_id": vid, "warnings": warnings}


@app.post("/api/files/{file_id}/versions")
async def upload_version(file_id: str, file: UploadFile = File(...), conn=Depends(get_conn), uid=Depends(me)):
    authz.authorize_resource(conn, uid, "upload", "file", file_id)
    data = await file.read(config.MAX_UPLOAD_BYTES + 1)
    vid, warnings = F.upload_new_version(conn, uid, file_id, file.filename or "", data)
    return {"version_id": vid, "warnings": warnings}


class MoveIn(BaseModel):
    parent_id: str | None = None


class NameIn(BaseModel):
    name: str


@app.post("/api/files/{file_id}/move")
def move_file(file_id: str, b: MoveIn, conn=Depends(get_conn), uid=Depends(me)):
    F.move_item(conn, uid, "file", file_id, b.parent_id)
    return {"ok": True}


@app.post("/api/folders/{folder_id}/move")
def move_folder(folder_id: str, b: MoveIn, conn=Depends(get_conn), uid=Depends(me)):
    F.move_item(conn, uid, "folder", folder_id, b.parent_id)
    return {"ok": True}


@app.post("/api/files/{file_id}/rename")
def rename_file(file_id: str, b: NameIn, conn=Depends(get_conn), uid=Depends(me)):
    F.rename_item(conn, uid, "file", file_id, b.name)
    return {"ok": True}


@app.post("/api/folders/{folder_id}/rename")
def rename_folder(folder_id: str, b: NameIn, conn=Depends(get_conn), uid=Depends(me)):
    F.rename_item(conn, uid, "folder", folder_id, b.name)
    return {"ok": True}


_SEC = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


class SourceFlagIn(BaseModel):
    on: bool


@app.post("/api/files/{file_id}/review-source")
def review_source(file_id: str, b: SourceFlagIn, conn=Depends(get_conn), uid=Depends(me)):
    F.set_review_source(conn, uid, file_id, b.on)
    return {"ok": True}


@app.post("/api/files/{file_id}/archive")
def archive(file_id: str, b: SourceFlagIn, conn=Depends(get_conn), uid=Depends(me)):
    F.set_archived(conn, uid, file_id, b.on)
    return {"ok": True}


@app.get("/api/file-versions/{vid}/download")
def download(vid: str, conn=Depends(get_conn), uid=Depends(me)):
    data, v = F.read_original(conn, uid, vid)
    fname = v["original_name"].encode("ascii", "replace").decode()
    return Response(data, media_type=v["mime"], headers={**_SEC, "Content-Disposition": f'attachment; filename="{fname}"'})


@app.get("/api/file-versions/{vid}/preview")
def preview(vid: str, conn=Depends(get_conn), uid=Depends(me)):
    data, v = F.read_original(conn, uid, vid)
    if v["mime"] != "application/pdf":
        raise HTTPException(415, "PDF preview only; Word files are shown as text.")
    return Response(data, media_type="application/pdf", headers={**_SEC, "Content-Disposition": "inline", "Content-Security-Policy": "sandbox"})


@app.get("/api/file-versions/{vid}/text")
def extracted(vid: str, conn=Depends(get_conn), uid=Depends(me)):
    return JSONResponse(F.read_extracted(conn, uid, vid), headers=_SEC)


@app.post("/api/files/{file_id}/import")
def import_doc(file_id: str, b: NameIn | None = None, conn=Depends(get_conn), uid=Depends(me)):
    did, bid, rid = F.import_as_document(conn, uid, file_id, b.name if b else None)
    return {"document_id": did, "branch_id": bid, "revision_id": rid}


@app.get("/api/files/{file_id}/reference-check")
def ref_check(file_id: str, conn=Depends(get_conn), uid=Depends(me)):
    g = authz.authorize_resource(conn, uid, "read", "file", file_id)
    return findings.reference_check(conn, g.case_id, file_id, g.role)


@app.get("/api/search")
def search(q: str, case_id: str | None = None, conn=Depends(get_conn), uid=Depends(me)):
    return F.search(conn, uid, q, case_id)


# ------------------------------------------------------------------ review table
@app.get("/api/cases/{case_id}/review-table")
def review_table(case_id: str, conn=Depends(get_conn), uid=Depends(me)):
    authz.authorize(conn, uid, "read", case_id)
    return findings.build_review_table(conn, case_id)


class CorrIn(BaseModel):
    kind: str
    value: str
    note: str = ""


@app.post("/api/cases/{case_id}/corrections")
def correction(case_id: str, b: CorrIn, conn=Depends(get_conn), uid=Depends(me)):
    with db.tx(conn):
        authz.authorize(conn, uid, "edit", case_id)
        cid = findings.add_correction(conn, case_id, b.kind, b.value, b.note, uid)
        db.audit(conn, uid, case_id, "finding.correction", "finding_correction", cid, None, kind=b.kind)
    return {"id": cid}


@app.post("/api/corrections/{cid}/confirm")
def confirm_correction(cid: str, conn=Depends(get_conn), uid=Depends(me)):
    with db.tx(conn):
        g = authz.authorize_resource(conn, uid, "approve", "finding_correction", cid)
        authz.require_partner_now(conn, uid, g.case_id)
        conn.execute("UPDATE finding_corrections SET partner_confirmed_by=?, confirmed_at=? WHERE id=?", (uid, clock.now(), cid))
        db.audit(conn, uid, g.case_id, "finding.confirm", "finding_correction", cid)
    return {"ok": True}


# ------------------------------------------------------------------ branches, ops
@app.get("/api/branches/{bid}")
def branch(bid: str, conn=Depends(get_conn), uid=Depends(me)):
    g = authz.authorize_resource(conn, uid, "read", "branch", bid)
    br = conn.execute("SELECT * FROM branches WHERE id=?", (bid,)).fetchone()
    d = conn.execute("SELECT * FROM documents WHERE id=?", (br["document_id"],)).fetchone()
    snap = hub.snapshot(uid, bid)
    others = [dict(id=b["id"], name=b["name"]) for b in conn.execute("SELECT id,name FROM branches WHERE document_id=? ORDER BY created_at", (d["id"],))]
    conflicts = []
    for c in conn.execute("SELECT * FROM edit_conflicts WHERE branch_id=? AND status='open'", (bid,)):
        u = lambda x: crypto.unseal_json(conn, g.case_id, x) if x else None
        who = conn.execute("SELECT name FROM users WHERE id=?", (c["author_id"],)).fetchone()
        now = next((b["markup"] for b in snap["blocks"] if b["id"] == c["block_id"]), None)
        conflicts.append(dict(id=c["id"], block_id=c["block_id"], kind=c["kind"], base=u(c["base_enc"]), current=now, incoming=u(c["incoming_enc"]),
                              by=who["name"] if who else "?", at=c["created_at"]))
    return {**snap, "name": br["name"], "document": {"id": d["id"], "title": d["title"], "case_id": g.case_id, "file_id": d["file_id"], "source_version_id": d["source_version_id"]},
            "branches": others, "role": g.role, "comments": C.list_for_branch(conn, uid, bid), "conflicts": conflicts}


@app.get("/api/branches/{bid}/blocks/{block_id}/story")
def clause_story(bid: str, block_id: str, conn=Depends(get_conn), uid=Depends(me)):
    return ST.story(conn, uid, bid, block_id)


@app.get("/api/branches/{bid}/instruction-check")
def instruction_check(bid: str, conn=Depends(get_conn), uid=Depends(me)):
    return {"items": IC.for_branch(conn, uid, bid)}


@app.get("/api/branches/{bid}/history")
def hist(bid: str, conn=Depends(get_conn), uid=Depends(me)):
    authz.authorize_resource(conn, uid, "read", "branch", bid)
    return R.history(conn, bid)


@app.get("/api/revisions/{rid}")
def revision(rid: str, conn=Depends(get_conn), uid=Depends(me)):
    authz.authorize_resource(conn, uid, "read", "revision", rid)
    return {"id": rid, "blocks": R.load_blocks(conn, rid)}


@app.get("/api/revisions/{a}/compare/{b}")
def compare_revisions(a: str, b: str, conn=Depends(get_conn), uid=Depends(me)):
    """Both versions are authorized separately (each resolves to its own case) before anything is read."""
    authz.authorize_resource(conn, uid, "read", "revision", a)
    authz.authorize_resource(conn, uid, "read", "revision", b)
    return R.compare(conn, a, b)


class OpIn(BaseModel):
    op: dict


@app.post("/api/branches/{bid}/ops")
def post_op(bid: str, b: OpIn, conn=Depends(get_conn), uid=Depends(me)):
    """HTTP twin of the WebSocket 'op' message (same function, same checks)."""
    res = collab.apply_op(conn, uid, bid, b.op)
    hub.notify_threadsafe(bid)
    return res


class VersionIn(BaseModel):
    note: str


@app.post("/api/branches/{bid}/versions")
def save_named_version(bid: str, b: VersionIn, conn=Depends(get_conn), uid=Depends(me)):
    rid = collab.save_version(conn, uid, bid, b.note)
    hub.notify_threadsafe(bid)
    return {"revision_id": rid}


class BranchIn(BaseModel):
    name: str
    from_branch_id: str | None = None
    from_revision_id: str | None = None


@app.post("/api/documents/{did}/branches")
def mk_branch(did: str, b: BranchIn, conn=Depends(get_conn), uid=Depends(me)):
    return {"id": F.create_branch(conn, uid, did, b.name, b.from_revision_id, b.from_branch_id)}


class RestoreIn(BaseModel):
    revision_id: str


@app.post("/api/branches/{bid}/restore")
def restore(bid: str, b: RestoreIn, conn=Depends(get_conn), uid=Depends(me)):
    rid = R.restore(conn, uid, bid, b.revision_id)
    hub.notify_threadsafe(bid)
    return {"revision_id": rid}


class ResolveIn(BaseModel):
    choice: str
    text: str | None = None
    seen: str | None = None


@app.post("/api/conflicts/{cid}/resolve")
def resolve(cid: str, b: ResolveIn, conn=Depends(get_conn), uid=Depends(me)):
    res = collab.resolve_conflict(conn, uid, cid, b.choice, b.text, b.seen)
    hub.notify_threadsafe(conn.execute("SELECT branch_id FROM edit_conflicts WHERE id=?", (cid,)).fetchone()["branch_id"])
    return res


@app.get("/api/branches/{bid}/export")
def export_branch(bid: str, revision_id: str | None = None, conn=Depends(get_conn), uid=Depends(me)):
    g = authz.authorize_resource(conn, uid, "read", "branch", bid)
    br = conn.execute("SELECT * FROM branches WHERE id=?", (bid,)).fetchone()
    rid = revision_id or br["head_revision_id"]
    if R.get_revision(conn, rid)["document_id"] != br["document_id"]:
        raise authz.NotFound()
    data = B.export_docx(R.load_blocks(conn, rid))
    with db.tx(conn):
        db.audit(conn, uid, g.case_id, "document.export", "revision", rid, rid)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={**_SEC, "Content-Disposition": 'attachment; filename="export.docx"'})


class CommentIn(BaseModel):
    block_id: str
    body: str
    start: int | None = None
    end: int | None = None
    quote: str | None = None
    internal: bool | None = None
    mentions: list[str] = []


def _push_document(conn, branch_id, firm_only=False):
    """Comments belong to the document, so every open draft of it should show them."""
    for b in conn.execute("SELECT id FROM branches WHERE document_id=(SELECT document_id FROM branches WHERE id=?)", (branch_id,)).fetchall():
        hub.notify_threadsafe(b["id"], firm_only)


@app.post("/api/branches/{bid}/comments")
def add_comment(bid: str, b: CommentIn, conn=Depends(get_conn), uid=Depends(me)):
    cid = C.add_comment(conn, uid, bid, b.block_id, b.body, b.start, b.end, b.quote, b.internal, b.mentions)
    _push_document(conn, bid, bool(conn.execute("SELECT internal FROM comments WHERE id=?", (cid,)).fetchone()["internal"]))
    return {"id": cid}


class ReplyIn(BaseModel):
    body: str
    mentions: list[str] = []


@app.post("/api/comments/{cid}/replies")        # these two must stay above /{state}, which would catch them
def add_reply(cid: str, b: ReplyIn, conn=Depends(get_conn), uid=Depends(me)):
    rid = C.add_reply(conn, uid, cid, b.body, b.mentions)
    row = conn.execute("SELECT branch_id, internal FROM comments WHERE id=?", (rid,)).fetchone()
    _push_document(conn, row["branch_id"], bool(row["internal"]))
    return {"id": rid}


@app.post("/api/comments/{cid}/seen")
def comment_seen(cid: str, conn=Depends(get_conn), uid=Depends(me)):
    C.mark_seen(conn, uid, cid)
    return {"ok": True}


@app.post("/api/comments/{cid}/{state}")
def comment_state(cid: str, state: str, conn=Depends(get_conn), uid=Depends(me)):
    if state not in ("resolved", "open"):
        raise HTTPException(400, "bad state")
    C.set_state(conn, uid, cid, state)
    row = conn.execute("SELECT branch_id, internal FROM comments WHERE id=?", (cid,)).fetchone()
    _push_document(conn, row["branch_id"], bool(row["internal"]))
    return {"ok": True}


# ------------------------------------------------------------------ reviews
class ReviewIn(BaseModel):
    source_branch_id: str
    target_branch_id: str
    title: str


@app.post("/api/reviews")
def new_review(b: ReviewIn, conn=Depends(get_conn), uid=Depends(me)):
    return {"id": RV.create_review(conn, uid, b.source_branch_id, b.target_branch_id, b.title)}


@app.get("/api/reviews/{rid}")
def get_review(rid: str, conn=Depends(get_conn), uid=Depends(me)):
    return {**RV.review_detail(conn, uid, rid), "preview": RV.get_preview(conn, uid, rid)}


@app.post("/api/reviews/{rid}/submit")
def submit(rid: str, conn=Depends(get_conn), uid=Depends(me)):
    RV.submit_for_review(conn, uid, rid)
    return {"ok": True}


class RCommentIn(BaseModel):
    body: str
    kind: str = "comment"
    internal: bool | None = None


@app.post("/api/reviews/{rid}/comments")
def rcomment(rid: str, b: RCommentIn, conn=Depends(get_conn), uid=Depends(me)):
    RV.review_comment(conn, uid, rid, b.body, "changes" if b.kind == "changes" else "comment", b.internal)
    return {"ok": True}


class PreviewIn(BaseModel):
    resolutions: dict = {}


@app.post("/api/reviews/{rid}/preview")
def mk_preview(rid: str, b: PreviewIn, conn=Depends(get_conn), uid=Depends(me)):
    RV.create_preview(conn, uid, rid, b.resolutions)
    return RV.get_preview(conn, uid, rid)


class ApproveIn(BaseModel):
    preview_id: str


@app.post("/api/reviews/{rid}/approve")
def approve(rid: str, b: ApproveIn, conn=Depends(get_conn), uid=Depends(me), idempotency_key: str | None = Header(None)):
    return {"approval_id": RV.approve(conn, uid, rid, b.preview_id, idempotency_key)}


@app.post("/api/reviews/{rid}/merge")
def merge(rid: str, conn=Depends(get_conn), uid=Depends(me), idempotency_key: str | None = Header(None)):
    res = RV.merge(conn, uid, rid, idempotency_key)
    hub.notify_threadsafe(conn.execute("SELECT target_branch_id FROM review_requests WHERE id=?", (rid,)).fetchone()["target_branch_id"])
    return res


@app.get("/api/reviews/{rid}/export")
def export_merged(rid: str, conn=Depends(get_conn), uid=Depends(me)):
    authz.authorize_resource(conn, uid, "read", "review", rid)
    m = conn.execute("SELECT revision_id FROM merges WHERE review_id=?", (rid,)).fetchone()
    if not m:
        raise RV.Conflict409("This review has not been merged yet.")
    return Response(B.export_docx(R.load_blocks(conn, m["revision_id"])),
                    media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={**_SEC, "Content-Disposition": 'attachment; filename="approved-version.docx"'})


# ------------------------------------------------------------------ AI
class AIIn(BaseModel):
    block_id: str
    start: int
    end: int
    instruction: str
    demo_mode: str = "NORMAL"
    quote: str | None = None
    provider: str = "demo"


@app.post("/api/branches/{bid}/ai")
def ai_new(bid: str, b: AIIn, conn=Depends(get_conn), uid=Depends(me)):
    return {"id": ai.create_request(conn, uid, bid, b.block_id, b.start, b.end, b.instruction, b.demo_mode, b.provider, quote=b.quote)}


@app.get("/api/branches/{bid}/ai")
def ai_list(bid: str, conn=Depends(get_conn), uid=Depends(me)):
    return ai.list_requests(conn, uid, bid)


@app.get("/api/ai/{rid}")
def ai_get(rid: str, conn=Depends(get_conn), uid=Depends(me)):
    return ai.get_request(conn, uid, rid)


def _branch_of_ai(conn, rid):
    return conn.execute("SELECT branch_id FROM ai_requests WHERE id=?", (rid,)).fetchone()["branch_id"]


@app.post("/api/ai/{rid}/accept")
def ai_accept(rid: str, conn=Depends(get_conn), uid=Depends(me)):
    res = ai.accept(conn, uid, rid)
    if res.get("error"):
        return _err(409, res["error"], res["code"])
    hub.notify_threadsafe(_branch_of_ai(conn, rid))
    return res


@app.post("/api/ai/{rid}/undo")
def ai_undo(rid: str, conn=Depends(get_conn), uid=Depends(me)):
    res = ai.undo(conn, uid, rid)
    hub.notify_threadsafe(_branch_of_ai(conn, rid))
    return res


@app.post("/api/ai/{rid}/reject")
def ai_reject(rid: str, conn=Depends(get_conn), uid=Depends(me)):
    ai.reject(conn, uid, rid)
    return {"ok": True}


@app.post("/api/ai/{rid}/cancel")
def ai_cancel(rid: str, conn=Depends(get_conn), uid=Depends(me)):
    return ai.cancel(conn, uid, rid)


@app.post("/api/ai/{rid}/retry")
def ai_retry(rid: str, conn=Depends(get_conn), uid=Depends(me)):
    ai.retry(conn, uid, rid)
    return {"ok": True}


@app.post("/api/ai/{rid}/rerun")
def ai_rerun(rid: str, conn=Depends(get_conn), uid=Depends(me)):
    return {"id": ai.rerun_on_current(conn, uid, rid)}


class FbIn(BaseModel):
    text: str


@app.post("/api/ai/{rid}/feedback")
def ai_fb(rid: str, b: FbIn, conn=Depends(get_conn), uid=Depends(me)):
    ai.set_feedback(conn, uid, rid, b.text)
    return {"ok": True}


@app.post("/api/ai/{rid}/demo-deliver")
def ai_deliver(rid: str, conn=Depends(get_conn), uid=Depends(me)):
    """DEMO CONTROL: release the held prepared reply (simulates a slow network). It still goes through the full gate."""
    authz.authorize_resource(conn, uid, "ai_use", "ai_request", rid)
    return {"delivered": ai.deliver_pending(conn, rid, include_held=True)}


class CtxIn(BaseModel):
    text: str
    source: str = ""


@app.post("/api/cases/{case_id}/context")
def ctx_add(case_id: str, b: CtxIn, conn=Depends(get_conn), uid=Depends(me)):
    return {"id": ai.add_context(conn, uid, case_id, b.text, b.source)}


@app.put("/api/context/{cid}")
def ctx_upd(cid: str, b: CtxIn, conn=Depends(get_conn), uid=Depends(me)):
    ai.update_context(conn, uid, cid, b.text, b.source or None)
    return {"ok": True}


@app.delete("/api/context/{cid}")
def ctx_del(cid: str, conn=Depends(get_conn), uid=Depends(me)):
    ai.delete_context(conn, uid, cid)
    return {"ok": True}


class SvcIn(BaseModel):
    provider: str
    allowed: bool


@app.put("/api/cases/{case_id}/ai-services")
def ai_svc(case_id: str, b: SvcIn, conn=Depends(get_conn), uid=Depends(me)):
    ai.set_service(conn, uid, case_id, b.provider, b.allowed)
    return {"ok": True}


# ------------------------------------------------------------------ client questions, clause approval, Matter Pulse
class AskIn(BaseModel):
    question: str
    wording: str
    client_id: str


class AnswerIn(BaseModel):
    answer: str
    note: str = ""


class WordingIn(BaseModel):
    wording: str


@app.get("/api/cases/{case_id}/clients")
def case_clients(case_id: str, conn=Depends(get_conn), uid=Depends(me)):
    return CQ.clients(conn, uid, case_id)


@app.delete("/api/cases/{case_id}/clients/{client_id}")
def client_remove(case_id: str, client_id: str, conn=Depends(get_conn), uid=Depends(me)):
    CQ.remove_client(conn, uid, case_id, client_id)
    return {"ok": True}


@app.post("/api/branches/{branch_id}/blocks/{block_id}/questions")
def client_ask(branch_id: str, block_id: str, b: AskIn, conn=Depends(get_conn), uid=Depends(me)):
    return {"id": CQ.ask(conn, uid, branch_id, block_id, b.question, b.wording, b.client_id)}


@app.get("/api/client/questions")
def client_list(conn=Depends(get_conn), uid=Depends(me)):
    return CQ.mine(conn, uid)


@app.post("/api/client/questions/{question_id}/answer")
def client_answer(question_id: str, b: AnswerIn, conn=Depends(get_conn), uid=Depends(me)):
    CQ.answer(conn, uid, question_id, b.answer, b.note)
    return {"ok": True}


@app.post("/api/branches/{branch_id}/blocks/{block_id}/approve")
def clause_approve(branch_id: str, block_id: str, b: WordingIn, conn=Depends(get_conn), uid=Depends(me)):
    CQ.approve_clause(conn, uid, branch_id, block_id, b.wording)
    return {"ok": True}


@app.get("/api/cases/{case_id}/pulse")
def matter_pulse(case_id: str, conn=Depends(get_conn), uid=Depends(me)):
    return CQ.pulse(conn, uid, case_id)


# ------------------------------------------------------------------ websocket + static UI
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    await hub.handle(ws)


@app.get("/api/health")
def health():
    return {"ok": True}


_static = Path(__file__).resolve().parents[2] / "frontend" / "out"
if _static.exists():
    app.mount("/", StaticFiles(directory=str(_static), html=True), name="ui")
