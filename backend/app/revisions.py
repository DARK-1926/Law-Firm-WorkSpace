"""Immutable revisions (full snapshots), history DAG, common ancestors, restore, stale-review handling."""
import json

from . import blocks as B, clock, crypto, db
from .authz import NotFound


def case_of_doc(conn, document_id):
    r = conn.execute("SELECT case_id FROM documents WHERE id=?", (document_id,)).fetchone()
    if not r:
        raise NotFound()
    return r["case_id"]


def get_revision(conn, rev_id):
    r = conn.execute("SELECT * FROM revisions WHERE id=?", (rev_id,)).fetchone()
    if not r:
        raise NotFound()
    return r


def load_blocks(conn, rev_id) -> list[dict]:
    r = get_revision(conn, rev_id)
    return crypto.unseal_json(conn, case_of_doc(conn, r["document_id"]), r["blocks_enc"])


def commit_revision(conn, document_id, branch_id, parent_ids, author_id, note, kind, blocks, skip_review=None) -> str:
    """Caller MUST be inside db.tx(). Inserts one immutable revision and moves the branch head."""
    case_id = case_of_doc(conn, document_id)
    seq = conn.execute("SELECT COALESCE(MAX(seq),0)+1 s FROM revisions WHERE branch_id=?", (branch_id,)).fetchone()["s"]
    rid = db.new_id("rev")
    conn.execute(
        "INSERT INTO revisions(id,document_id,branch_id,parent_ids,seq,author_id,note,kind,blocks_enc,content_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (rid, document_id, branch_id, json.dumps(parent_ids), seq, author_id, note, kind,
         crypto.seal_json(conn, case_id, blocks), B.doc_hash(blocks), clock.now()))
    conn.execute("UPDATE branches SET head_revision_id=? WHERE id=?", (rid, branch_id))
    mark_reviews_stale(conn, branch_id, rid, skip_review)
    return rid


def mark_reviews_stale(conn, branch_id, new_rev, skip_review=None):
    """A new revision on a branch invalidates approvals/previews that were bound to the old heads."""
    rows = conn.execute("SELECT id,case_id,state FROM review_requests WHERE (source_branch_id=? OR target_branch_id=?) AND state IN('Approved','In Review','Changes Requested')",
                        (branch_id, branch_id)).fetchall()
    for r in rows:
        if r["id"] == skip_review:      # the review whose own merge created this revision keeps its (about to be 'used') approval
            continue
        n = conn.execute("UPDATE approvals SET status='superseded', reason='a branch changed after approval' WHERE review_id=? AND status='valid'", (r["id"],)).rowcount
        conn.execute("UPDATE merge_previews SET superseded_at=? WHERE review_id=? AND superseded_at IS NULL", (clock.now(), r["id"]))
        if r["state"] == "Approved":
            conn.execute("UPDATE review_requests SET state='In Review', updated_at=? WHERE id=?", (clock.now(), r["id"]))
            db.audit(conn, None, r["case_id"], "approval.superseded", "review", r["id"], new_rev, approvals=n)


class NoCleanBase(Exception):
    pass


def _reach(parents: dict, start) -> set:
    """Every revision reachable from `start` (a list of ids), following parent links held in memory."""
    seen, stack = set(), list(start)
    while stack:
        x = stack.pop()
        if x not in seen:
            seen.add(x)
            stack += parents[x]
    return seen


def best_common_ancestor(conn, a_rev, b_rev) -> str:
    """Shared starting version. Stops (NoCleanBase) when there is none or it is ambiguous.
    The parent links are read once, so the cost grows linearly with the length of the history."""
    document_id = get_revision(conn, a_rev)["document_id"]
    parents = {r["id"]: json.loads(r["parent_ids"]) for r in conn.execute("SELECT id,parent_ids FROM revisions WHERE document_id=?", (document_id,))}
    if b_rev not in parents:
        raise NoCleanBase("The two branches share no saved version, so there is no starting copy to compare against.")
    common = _reach(parents, [a_rev]) & _reach(parents, [b_rev])
    if not common:
        raise NoCleanBase("The two branches share no saved version, so there is no starting copy to compare against.")
    older = _reach(parents, [p for c in common for p in parents[c]])   # anything that is an ancestor of another shared version
    best = [c for c in common if c not in older]
    if len(best) != 1:
        raise NoCleanBase("The branches have several equally good starting versions (criss-cross history); merge is stopped so nothing is guessed.")
    return best[0]


def history(conn, branch_id) -> list[dict]:
    """First-parent walk from head, plus merge parents shown."""
    b = conn.execute("SELECT head_revision_id FROM branches WHERE id=?", (branch_id,)).fetchone()
    out, cur = [], b["head_revision_id"]
    while cur:
        r = get_revision(conn, cur)
        parents = json.loads(r["parent_ids"])
        u = conn.execute("SELECT name FROM users WHERE id=?", (r["author_id"],)).fetchone()
        br = conn.execute("SELECT name FROM branches WHERE id=?", (r["branch_id"],)).fetchone()
        out.append({"id": r["id"], "branch_id": r["branch_id"], "branch": br["name"] if br else None, "seq": r["seq"], "author": u["name"] if u else r["author_id"], "author_id": r["author_id"],
                    "note": r["note"], "kind": r["kind"], "parents": parents, "created_at": r["created_at"], "hash": r["content_hash"][:12]})
        cur = parents[0] if parents else None
    return out


def restore(conn, user_id, branch_id, from_rev, note=None):
    """Restoring old text creates a NEW revision after the current head; old revisions untouched."""
    from .authz import authorize_resource
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "edit", "branch", branch_id)
        br = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
        src = get_revision(conn, from_rev)
        if case_of_doc(conn, src["document_id"]) != g.case_id or src["document_id"] != br["document_id"]:
            raise NotFound()
        rid = commit_revision(conn, br["document_id"], branch_id, [br["head_revision_id"]], user_id,
                              note or f"Restored text of revision #{src['seq']}", "restore", load_blocks(conn, from_rev))
        db.audit(conn, user_id, g.case_id, "revision.restore", "branch", branch_id, rid, restored_from=from_rev)
    return rid


def word_diff(before: str, after: str) -> list[dict]:
    """[{"op": "equal" | "delete" | "insert", "text"}], word by word."""
    import difflib, re
    wa, wb = (re.findall(r"\S+|\s+", t) for t in (before, after))
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, wa, wb, autojunk=False).get_opcodes():
        if tag == "equal":
            out.append({"op": "equal", "text": "".join(wa[i1:i2])})
        else:
            if i2 > i1:
                out.append({"op": "delete", "text": "".join(wa[i1:i2])})
            if j2 > j1:
                out.append({"op": "insert", "text": "".join(wb[j1:j2])})
    return out


def compare(conn, a_rev: str, b_rev: str) -> dict:
    """Block-by-block comparison of two revisions of the SAME document (a = older/left, b = newer/right).
    Paragraphs are matched by their stable block id; changed ones get a word-level diff."""
    import difflib
    ra, rb = get_revision(conn, a_rev), get_revision(conn, b_rev)
    if ra["document_id"] != rb["document_id"]:
        raise ValueError("The two versions belong to different documents and cannot be compared.")
    return {"a": a_rev, "b": b_rev, **compare_blocks(load_blocks(conn, a_rev), load_blocks(conn, b_rev))}


def compare_blocks(A: list, Bk: list) -> dict:
    """Added, removed, changed and moved paragraphs between two block lists (A = before)."""
    import difflib
    am, bm = {b["id"]: b for b in A}, {b["id"]: b for b in Bk}
    changes, same = [], 0
    for blk in Bk:
        old = am.get(blk["id"])
        if old is None:
            changes.append({"block_id": blk["id"], "status": "added", "before": None, "after": B.plain(blk["markup"]),
                            "diff": [{"op": "insert", "text": B.plain(blk["markup"])}]})
            continue
        ta, tb = B.plain(old["markup"]), B.plain(blk["markup"])
        fmt_changed = old["markup"] != blk["markup"] and ta == tb
        type_changed = (old["type"], old.get("level", 0)) != (blk["type"], blk.get("level", 0))
        if ta == tb and not fmt_changed and not type_changed:
            same += 1
            continue
        diff = word_diff(ta, tb)
        note = []
        if type_changed:
            note.append(f"paragraph type {old['type']} -> {blk['type']}")
        if fmt_changed:
            note.append("bold/italic changed")
        changes.append({"block_id": blk["id"], "status": "changed", "before": ta, "after": tb, "diff": diff, "note": "; ".join(note)})
    for blk in A:
        if blk["id"] not in bm:
            changes.append({"block_id": blk["id"], "status": "removed", "before": B.plain(blk["markup"]), "after": None,
                            "diff": [{"op": "delete", "text": B.plain(blk["markup"])}]})
    common_a = [i for i in (b["id"] for b in A) if i in bm]
    common_b = [i for i in (b["id"] for b in Bk) if i in am]
    if common_a != common_b:
        keep = set()
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, common_a, common_b, autojunk=False).get_opcodes():
            if tag == "equal":
                keep.update(common_a[i1:i2])
        for i in common_b:
            if i not in keep:
                ex = next((c for c in changes if c["block_id"] == i), None)
                if ex:
                    ex["moved"] = True
                else:
                    changes.append({"block_id": i, "status": "moved", "before": B.plain(am[i]["markup"]), "after": B.plain(bm[i]["markup"]), "diff": []})
    return {"changes": changes, "unchanged": same}
