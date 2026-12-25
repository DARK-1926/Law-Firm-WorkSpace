"""Folders, encrypted file storage, upload validation, document import, case-scoped search."""
import hashlib
import io
import re
import uuid
import zipfile

from . import blocks as B, clock, config, crypto, db, findings, revisions as R
from .authz import NotFound, allowed_case_ids, authorize, authorize_resource

ALLOWED = {".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".pdf": "application/pdf"}


class BadUpload(Exception):
    pass


def clean_name(name: str) -> str:
    name = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", (name or "").strip())[:150]
    if not name or name in (".", ".."):
        raise BadUpload("That name is not valid.")
    return name


def validate_upload(name: str, data: bytes) -> str:
    name = clean_name(name)
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    if ext not in ALLOWED:
        raise BadUpload("Only .docx and .pdf files are accepted.")
    if len(data) == 0:
        raise BadUpload("The file is empty.")
    if len(data) > config.MAX_UPLOAD_BYTES:
        raise BadUpload(f"The file is larger than {config.MAX_UPLOAD_BYTES // (1024*1024)} MB.")
    if ext == ".pdf" and not data.startswith(b"%PDF-"):
        raise BadUpload("The file content is not a PDF.")
    if ext == ".docx":
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            names = set(z.namelist())
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                raise BadUpload("The file content is not a Word document.")
            if sum(i.file_size for i in z.infolist()) > 100 * 1024 * 1024:
                raise BadUpload("The Word file expands to an unsafe size.")
        except zipfile.BadZipFile:
            raise BadUpload("The file content is not a Word document.")
    return ext


def _extract(ext, data):
    try:
        return _parse(ext, data)
    except BadUpload:
        raise
    except Exception:           # right first bytes but damaged inside: a clear refusal, not a server error
        raise BadUpload("The file could not be read. It may be damaged or password-protected.")


def _parse(ext, data):
    return B.import_docx(data) if ext == ".docx" else B.extract_pdf(data)


def add_version(conn, user_id, case_id, file_id, name, data: bytes, *, source_key=None):
    """Caller inside tx. Stores the ORIGINAL bytes encrypted and never modifies them."""
    ext = validate_upload(name, data)
    blocks, warnings = _extract(ext, data)
    src = B.to_source_blocks([dict(b) for b in blocks])
    blob = uuid.uuid4().hex + ".bin"
    (config.data_dir() / "blobs" / blob).write_bytes(crypto.seal(conn, case_id, data))
    prev = conn.execute("SELECT id,version_no FROM file_versions WHERE file_id=? ORDER BY version_no DESC LIMIT 1", (file_id,)).fetchone()
    vid = db.new_id("fv")
    conn.execute("INSERT INTO file_versions(id,file_id,version_no,replaces_version_id,sha256,size,blob_name,mime,original_name,uploaded_by,uploaded_at,extracted_enc) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                 (vid, file_id, (prev["version_no"] + 1) if prev else 1, prev["id"] if prev else None, hashlib.sha256(data).hexdigest(),
                  len(data), blob, ALLOWED[ext], clean_name(name), user_id, clock.now(), crypto.seal_json(conn, case_id, {"blocks": src, "warnings": warnings})))
    findings.store_for_version(conn, case_id, vid, src)
    return vid, blocks, warnings


def upload_file(conn, user_id, case_id, folder_id, name, data, *, source_key=None, review_source=False):
    with db.tx(conn):
        authorize(conn, user_id, "upload", case_id)
        if folder_id:
            f = conn.execute("SELECT case_id,deleted_at FROM folders WHERE id=?", (folder_id,)).fetchone()
            if not f or f["case_id"] != case_id or f["deleted_at"]:
                raise NotFound()
        fid = db.new_id("f")
        conn.execute("INSERT INTO files(id,case_id,folder_id,name,source_key,review_source) VALUES(?,?,?,?,?,?)",
                     (fid, case_id, folder_id, clean_name(name), source_key, 1 if review_source else 0))
        vid, blocks, warnings = add_version(conn, user_id, case_id, fid, name, data)
        db.audit(conn, user_id, case_id, "file.upload", "file", fid, None, version=vid, size=len(data))
    return fid, vid, warnings


def upload_new_version(conn, user_id, file_id, name, data):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "upload", "file", file_id)
        old = conn.execute("SELECT mime FROM file_versions WHERE file_id=? ORDER BY version_no DESC LIMIT 1", (file_id,)).fetchone()
        if old and ALLOWED.get(validate_upload(name, data)) != old["mime"]:
            raise BadUpload("A new version must be the same kind of file (Word stays Word, PDF stays PDF).")
        vid, _, warnings = add_version(conn, user_id, g.case_id, file_id, name, data)
        db.audit(conn, user_id, g.case_id, "file.new_version", "file", file_id, None, version=vid, size=len(data))
    return vid, warnings


def set_review_source(conn, user_id, file_id, on: bool):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "upload", "file", file_id)
        conn.execute("UPDATE files SET review_source=? WHERE id=?", (1 if on else 0, file_id))
        db.audit(conn, user_id, g.case_id, "file.review_source", "file", file_id, None, on=bool(on))


def set_archived(conn, user_id, file_id, on: bool):
    """Archiving keeps the file and every old link; its values are then labelled 'Older version'."""
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "upload", "file", file_id)
        conn.execute("UPDATE files SET archived_at=? WHERE id=?", (clock.now() if on else None, file_id))
        db.audit(conn, user_id, g.case_id, "file.archive" if on else "file.restore", "file", file_id)


def read_original(conn, user_id, version_id):
    g = authorize_resource(conn, user_id, "read", "file_version", version_id)
    v = conn.execute("SELECT v.*, f.name fname FROM file_versions v JOIN files f ON f.id=v.file_id WHERE v.id=?", (version_id,)).fetchone()
    p = config.data_dir() / "blobs" / v["blob_name"]
    if not p.exists():
        raise NotFound()
    data = crypto.unseal(conn, g.case_id, p.read_bytes())
    with db.tx(conn):
        db.audit(conn, user_id, g.case_id, "file.read", "file_version", version_id, None)
    return data, v


def read_extracted(conn, user_id, version_id):
    g = authorize_resource(conn, user_id, "read", "file_version", version_id)
    v = conn.execute("SELECT * FROM file_versions WHERE id=?", (version_id,)).fetchone()
    f = conn.execute("SELECT * FROM files WHERE id=?", (v["file_id"],)).fetchone()
    badge, avail = findings.source_state(conn, g.case_id, v, f)
    if not avail:
        return {"badge": badge, "blocks": [], "file_name": f["name"], "version_no": v["version_no"], "available": False}
    ex = crypto.unseal_json(conn, g.case_id, v["extracted_enc"])
    return {"badge": badge, "blocks": ex["blocks"], "warnings": ex["warnings"], "file_name": f["name"], "version_no": v["version_no"],
            "available": True, "mime": v["mime"], "version_id": v["id"], "sha256": v["sha256"]}


def create_folder(conn, user_id, case_id, parent_id, name):
    with db.tx(conn):
        authorize(conn, user_id, "upload", case_id)
        if parent_id:
            p = conn.execute("SELECT case_id FROM folders WHERE id=? AND deleted_at IS NULL", (parent_id,)).fetchone()
            if not p or p["case_id"] != case_id:
                raise NotFound()
        fid = db.new_id("fo")
        conn.execute("INSERT INTO folders(id,case_id,parent_id,name) VALUES(?,?,?,?)", (fid, case_id, parent_id, clean_name(name)))
        db.audit(conn, user_id, case_id, "folder.create", "folder", fid)
    return fid


def _is_descendant(conn, folder_id, maybe_ancestor):
    cur = folder_id
    while cur:
        if cur == maybe_ancestor:
            return True
        r = conn.execute("SELECT parent_id FROM folders WHERE id=?", (cur,)).fetchone()
        cur = r["parent_id"] if r else None
    return False


def move_item(conn, user_id, kind, item_id, new_parent_id):
    """kind: 'file' | 'folder'. Target folder must be in the same case (no cross-case moves)."""
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "upload", kind, item_id)
        if new_parent_id:
            t = conn.execute("SELECT case_id FROM folders WHERE id=? AND deleted_at IS NULL", (new_parent_id,)).fetchone()
            if not t or t["case_id"] != g.case_id:
                raise NotFound()
            if kind == "folder" and _is_descendant(conn, new_parent_id, item_id):
                raise BadUpload("A folder cannot be moved into itself.")
        if kind == "file":
            conn.execute("UPDATE files SET folder_id=? WHERE id=?", (new_parent_id, item_id))
        else:
            conn.execute("UPDATE folders SET parent_id=? WHERE id=?", (new_parent_id, item_id))
        db.audit(conn, user_id, g.case_id, f"{kind}.move", kind, item_id)


def rename_item(conn, user_id, kind, item_id, name):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "upload", kind, item_id)
        conn.execute(f"UPDATE {'files' if kind == 'file' else 'folders'} SET name=? WHERE id=?", (clean_name(name), item_id))
        db.audit(conn, user_id, g.case_id, f"{kind}.rename", kind, item_id)


def list_case_tree(conn, user_id, case_id):
    authorize(conn, user_id, "read", case_id)
    folders = [dict(r) for r in conn.execute("SELECT id,parent_id,name FROM folders WHERE case_id=? AND deleted_at IS NULL ORDER BY name", (case_id,))]
    files = []
    for f in conn.execute("SELECT * FROM files WHERE case_id=? ORDER BY name", (case_id,)):
        vers = [dict(id=v["id"], version_no=v["version_no"], size=v["size"], mime=v["mime"], uploaded_at=v["uploaded_at"], sha256=v["sha256"])
                for v in conn.execute("SELECT * FROM file_versions WHERE file_id=? ORDER BY version_no", (f["id"],))]
        d = conn.execute("SELECT id FROM documents WHERE file_id=?", (f["id"],)).fetchone()
        files.append({"id": f["id"], "folder_id": f["folder_id"], "name": f["name"], "archived": f["archived_at"] is not None,
                      "review_source": bool(f["review_source"]), "versions": vers, "document_id": d["id"] if d else None})
    docs = [dict(r) for r in conn.execute("SELECT id,title,file_id FROM documents WHERE case_id=? ORDER BY title", (case_id,))]
    return {"folders": folders, "files": files, "documents": docs}


def import_as_document(conn, user_id, file_id, title=None):
    """Make an editable draft (main branch, revision 1) from the newest docx version of a file."""
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "edit", "file", file_id)
        v = conn.execute("SELECT * FROM file_versions WHERE file_id=? ORDER BY version_no DESC LIMIT 1", (file_id,)).fetchone()
        f = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        ex = crypto.unseal_json(conn, g.case_id, v["extracted_enc"])["blocks"]
        blocks = [{"id": db.new_id("b"), "type": b["type"], "level": b.get("level", 0), "markup": b["markup"], "src": b["id"]} for b in ex]
        did = db.new_id("doc")
        conn.execute("INSERT INTO documents(id,case_id,file_id,title,source_version_id,created_by,created_at) VALUES(?,?,?,?,?,?,?)",
                     (did, g.case_id, file_id, title or f["name"], v["id"], user_id, clock.now()))
        bid = db.new_id("br")
        conn.execute("INSERT INTO branches(id,document_id,name,created_by,created_at) VALUES(?,?,?,?,?)", (bid, did, "main", user_id, clock.now()))
        rid = R.commit_revision(conn, did, bid, [], user_id, "Imported from " + f["name"], "import", blocks)
        db.audit(conn, user_id, g.case_id, "document.import", "document", did, rid)
    return did, bid, rid


def create_branch(conn, user_id, document_id, name, from_revision_id=None, from_branch_id=None):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "branch", "document", document_id)
        name = clean_name(name)
        if from_revision_id is None:
            fb = conn.execute("SELECT head_revision_id FROM branches WHERE id=? AND document_id=?", (from_branch_id, document_id)).fetchone()
            if not fb:
                raise NotFound()
            from_revision_id = fb["head_revision_id"]
        r = conn.execute("SELECT document_id FROM revisions WHERE id=?", (from_revision_id,)).fetchone()
        if not r or r["document_id"] != document_id:
            raise NotFound()
        if conn.execute("SELECT 1 FROM branches WHERE document_id=? AND name=?", (document_id, name)).fetchone():
            raise BadUpload("A branch with this name already exists.")
        bid = db.new_id("br")
        conn.execute("INSERT INTO branches(id,document_id,name,created_from_revision_id,created_by,created_at,head_revision_id) VALUES(?,?,?,?,?,?,?)",
                     (bid, document_id, name, from_revision_id, user_id, clock.now(), from_revision_id))
        db.audit(conn, user_id, g.case_id, "branch.create", "branch", bid, from_revision_id)
    return bid


def search(conn, user_id, query: str, case_id=None):
    """SQL is scoped to the user's currently readable cases BEFORE any text is looked at."""
    q = (query or "").strip().lower()
    if len(q) < 2:
        return []
    cases = allowed_case_ids(conn, user_id)
    if case_id:
        cases = [c for c in cases if c == case_id]
    out = []
    for cid in cases:
        for f in conn.execute("SELECT id,name FROM files WHERE case_id=?", (cid,)):
            v = conn.execute("SELECT * FROM file_versions WHERE file_id=? ORDER BY version_no DESC LIMIT 1", (f["id"],)).fetchone()
            hit = q in f["name"].lower()
            snippet = ""
            if v:
                try:
                    for b in crypto.unseal_json(conn, cid, v["extracted_enc"])["blocks"]:
                        t = B.plain(b["markup"])
                        i = t.lower().find(q)
                        if i >= 0:
                            hit = True
                            snippet = t[max(0, i - 40): i + 80]
                            break
                except Exception:
                    pass
            if hit:
                out.append({"case_id": cid, "file_id": f["id"], "version_id": v["id"] if v else None, "name": f["name"], "snippet": snippet})
        # the drafts people are working on, not only the files as uploaded
        for b in conn.execute("SELECT b.id, b.name, b.head_revision_id, d.title FROM branches b JOIN documents d ON d.id=b.document_id WHERE d.case_id=?", (cid,)):
            for block in R.load_blocks(conn, b["head_revision_id"]):
                t = B.plain(block["markup"])
                i = t.lower().find(q)
                if i >= 0:
                    out.append({"case_id": cid, "branch_id": b["id"], "name": f"{b['title']} (draft {b['name']})", "snippet": t[max(0, i - 40): i + 80]})
                    break
    return out
