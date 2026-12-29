"""Shared editing core: apply one client op to a branch, server-side, all-or-nothing and idempotent.

Order inside one BEGIN IMMEDIATE transaction (this order matters):
  1. authorize (fresh membership read)      -> a retry after revocation is REFUSED, never served from cache
  2. idempotency lookup (user_id, op_id)    -> duplicate returns the stored result, creates nothing
  3. apply changes block by block (3-way text merge or stored conflict)
  4. insert revision + idempotency row + audit in the SAME transaction"""
import contextlib
import json

from . import blocks as B, clock, crypto, db, merge3, revisions as R
from .authz import authorize_resource, NotFound

MAX_MARKUP = 50_000
TYPES = {"title", "heading", "paragraph", "bullet", "number"}


class BadOp(Exception):
    def __init__(self, message, block_id=None):
        super().__init__(message)
        self.block_id = block_id if isinstance(block_id, str) else None   # lets the client hold back just that paragraph


class ConflictStale(Exception):
    """The paragraph changed again after the conflict was recorded and the chosen text cannot be combined with it."""


def _valid_block(b):
    if b.get("type") not in TYPES or not isinstance(b.get("markup"), str) or len(b["markup"]) > MAX_MARKUP or not B.balanced(b["markup"]):
        raise BadOp("invalid block", b.get("id"))


def _check_shape(op: dict):
    """Refuse anything that is not the expected list-of-objects shape BEFORE touching the database."""
    for key in ("changes", "retypes", "inserts", "deletes", "moves"):
        items = op.get(key, [])
        if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
            raise BadOp(f"'{key}' must be a list of objects")
        for x in items:
            if key == "inserts":
                b = x.get("block")
                if not isinstance(b, dict) or not isinstance(b.get("id"), str) or not isinstance(b.get("type"), str):
                    raise BadOp("bad insert")
            elif not isinstance(x.get("block_id"), str):
                raise BadOp(f"'{key}' entries need a block_id")
            if key == "retypes" and not isinstance(x.get("type"), str):
                raise BadOp("bad retype", x.get("block_id"))
            if x.get("after_id") is not None and not isinstance(x.get("after_id"), str):
                raise BadOp("bad after_id")


def _conflict(conn, case_id, doc_id, branch_id, block_id, base, current, incoming, user_id, kind):
    cid = db.new_id("cf")
    enc = lambda v: crypto.seal_json(conn, case_id, v)
    conn.execute("INSERT INTO edit_conflicts(id,document_id,branch_id,block_id,base_enc,current_enc,incoming_enc,author_id,kind,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                 (cid, doc_id, branch_id, block_id, enc(base), enc(current), enc(incoming), user_id, kind, clock.now()))
    return cid


def apply_op(conn, user_id: str, branch_id: str, op: dict, *, action="edit", in_tx=False, kind="edit", note="autosave") -> dict:
    # `kind` and `note` are shown in history, so only SERVER code chooses them; anything in `op` is ignored.
    op_id = op.get("op_id")
    if not isinstance(op_id, str) or not (8 <= len(op_id) <= 80):
        raise BadOp("op_id required")
    _check_shape(op)
    with (contextlib.nullcontext() if in_tx else db.tx(conn)):
        g = authorize_resource(conn, user_id, action, "branch", branch_id)           # 1
        row = conn.execute("SELECT result_json FROM idempotency_keys WHERE user_id=? AND key=?", (user_id, op_id)).fetchone()
        if row:                                                                      # 2
            res = json.loads(row["result_json"]); res["duplicate"] = True
            if res.get("branch_id", branch_id) != branch_id:
                raise BadOp("this save id was already used on another draft")
            return res
        br = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
        doc_id = br["document_id"]
        head = br["head_revision_id"]
        cur = R.load_blocks(conn, head)
        by_id = {b["id"]: dict(b) for b in cur}
        order = [b["id"] for b in cur]
        touched, merged_ids, conflicts = [], [], []
        before = {b["id"]: dict(b) for b in cur}
        moved = set()
        for ch in op.get("changes", []):                                             # 3
            bid, base, new = ch.get("block_id"), ch.get("base"), ch.get("new")
            if not isinstance(new, str) or not isinstance(base, str) or len(new) > MAX_MARKUP:
                raise BadOp("paragraph is too long or not text", bid)
            if not B.balanced(new):
                raise BadOp("unbalanced markup", bid)
            blk = by_id.get(bid)
            if blk is None:
                conflicts.append(_conflict(conn, g.case_id, doc_id, branch_id, bid, base, None, new, user_id, "edit_vs_delete"))
                continue
            if blk["markup"] == new:
                continue
            if blk["markup"] == base:
                blk["markup"] = new; touched.append(bid)
            else:
                m, bad = merge3.merge_text(base, blk["markup"], new)
                if bad:
                    conflicts.append(_conflict(conn, g.case_id, doc_id, branch_id, bid, base, blk["markup"], new, user_id, "both_edited"))
                else:
                    blk["markup"] = m; touched.append(bid); merged_ids.append(bid)
        for ch in op.get("retypes", []):   # change block type (heading <-> paragraph ...)
            blk = by_id.get(ch.get("block_id"))
            if blk and ch.get("type") in TYPES:
                lvl = ch.get("level", 0)
                if isinstance(lvl, bool) or not isinstance(lvl, int) or not 0 <= lvl <= 6:
                    raise BadOp("bad heading level", blk["id"])
                blk["type"] = ch["type"]; blk["level"] = lvl; touched.append(blk["id"])
        # moves come first: a new paragraph is placed after its neighbour, which may itself have just moved
        for mv in op.get("moves", []):
            bid, after = mv.get("block_id"), mv.get("after_id")
            if bid in order:
                order.remove(bid)
                order.insert(order.index(after) + 1 if after in order else (0 if mv.get("at_start") else len(order)), bid)
                touched.append(bid)
                moved.add(bid)
        for ins in op.get("inserts", []):
            nb = ins.get("block") or {}
            _valid_block(nb)
            if not isinstance(nb.get("id"), str) or not nb["id"].startswith("b_"):
                raise BadOp("bad block id")
            if nb["id"] in by_id:
                continue                                    # already there (idempotent at block level)
            lvl = nb.get("level", 0)
            if isinstance(lvl, bool) or not isinstance(lvl, int) or not 0 <= lvl <= 6:
                raise BadOp("bad heading level")
            nb = {"id": nb["id"], "type": nb["type"], "level": lvl, "markup": nb["markup"]}
            by_id[nb["id"]] = nb
            after = ins.get("after_id")
            pos = order.index(after) + 1 if after in order else (0 if after is None and ins.get("at_start") else len(order))
            order.insert(pos, nb["id"]); touched.append(nb["id"])
        for d in op.get("deletes", []):
            blk = by_id.get(d.get("block_id"))
            if blk is None:
                continue
            if blk["markup"] == d.get("base"):
                del by_id[blk["id"]]; order.remove(blk["id"]); touched.append(blk["id"])
            else:
                conflicts.append(_conflict(conn, g.case_id, doc_id, branch_id, blk["id"], d.get("base", ""), blk["markup"], None, user_id, "delete_vs_edit"))
        new_blocks = [by_id[i] for i in order]
        rev_id, seq = head, None
        if touched:
            text = change_note(before, by_id, moved) if note == "autosave" else note
            rev_id = R.commit_revision(conn, doc_id, branch_id, [head], user_id, text, kind, new_blocks)
        seq = conn.execute("SELECT seq FROM revisions WHERE id=?", (rev_id,)).fetchone()["seq"]
        res = {"branch_id": branch_id, "status": "saved", "revision_id": rev_id, "seq": seq, "duplicate": False, "touched": sorted(set(touched)),
               "auto_merged": merged_ids, "conflicts": conflicts, "op_id": op_id}
        conn.execute("INSERT INTO idempotency_keys(user_id,key,action,result_json,created_at) VALUES(?,?,?,?,?)",
                     (user_id, op_id, "edit", json.dumps(res), clock.now()))
        db.audit(conn, user_id, g.case_id, "document.edit", "branch", branch_id, rev_id, op_id=op_id, blocks=len(set(touched)), conflicts=len(conflicts))
        if os_failpoint("EDIT_FAILPOINT"):
            raise RuntimeError("failpoint")
    return res


def change_note(before: dict, after: dict, moved: set) -> str:
    """Counts only, never document text: 'Edited 1 paragraph, added 1'."""
    edited = sum(1 for i in after if i in before and after[i] != before[i])
    counts = [("edited", edited), ("added", len(after.keys() - before.keys())), ("removed", len(before.keys() - after.keys())), ("moved", len(moved))]
    parts = [f"{verb} {n}" for verb, n in counts if n]
    if not parts:
        return "Saved"
    return (", ".join(parts) + " paragraph(s)").capitalize()


def save_version(conn, user_id: str, branch_id: str, note: str) -> str:
    """A named checkpoint: the same text saved as a new version with the lawyer's own change note."""
    note = (note or "").strip()[:200]
    if not note:
        raise ValueError("Write a short note saying what changed.")
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "edit", "branch", branch_id)
        br = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
        rid = R.commit_revision(conn, br["document_id"], branch_id, [br["head_revision_id"]], user_id, note, "version",
                                R.load_blocks(conn, br["head_revision_id"]))
        db.audit(conn, user_id, g.case_id, "document.version", "branch", branch_id, rid)
    return rid


def os_failpoint(name: str) -> bool:
    import os
    return os.environ.get(name) == "raise"


def _last_seen(conn, rev_id, block_id):
    """The paragraph as it last existed in this draft's history, and the ids that came before it."""
    while rev_id:
        blocks = R.load_blocks(conn, rev_id)
        for i, b in enumerate(blocks):
            if b["id"] == block_id:
                return b, [x["id"] for x in blocks[:i]]
        parents = json.loads(R.get_revision(conn, rev_id)["parent_ids"])
        rev_id = parents[0] if parents else None
    return None, []


def resolve_conflict(conn, user_id: str, conflict_id: str, choice: str, text: str | None = None, seen: str | None = None) -> dict:
    """choice: 'current' keeps the server text, 'incoming' uses the other user's text, 'custom' uses `text`.
    Applied as a normal revision; the conflict row keeps all three texts for history."""
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "resolve_conflict", "conflict", conflict_id)
        c = conn.execute("SELECT * FROM edit_conflicts WHERE id=?", (conflict_id,)).fetchone()
        if c["status"] != "open":
            return {"status": c["status"], "revision_id": c["resolved_revision_id"], "duplicate": True}
        u = lambda x: crypto.unseal_json(conn, g.case_id, x)
        current, incoming = u(c["current_enc"]), u(c["incoming_enc"])
        br = conn.execute("SELECT * FROM branches WHERE id=?", (c["branch_id"],)).fetchone()
        blocks = R.load_blocks(conn, br["head_revision_id"])
        blk = next((b for b in blocks if b["id"] == c["block_id"]), None)
        # `seen` is the text the person had on screen when choosing: if it is still the live text, they chose knowing it
        if blk is not None and current is not None and seen is not None and seen == blk["markup"]:
            current = seen
        if choice != "current" and choice != "custom" and blk is not None and current is None:
            if choice != "incoming" or incoming is None or blk["markup"] != incoming:     # someone restored it since
                raise ConflictStale("This paragraph was restored after the conflict was recorded, so nothing was overwritten. Keep the current text, or write combined text.")
        if choice == "current":
            rid = br["head_revision_id"]
        else:
            if choice == "custom":
                if not isinstance(text, str) or not B.balanced(text):
                    raise BadOp("bad text")
                val = text
            elif choice == "incoming":
                val = incoming
            else:
                raise BadOp("bad choice")
            # The paragraph may have changed AFTER this conflict was recorded: never overwrite that later work.
            if blk is not None and current is not None and blk["markup"] != current and val is not None:
                merged, bad = merge3.merge_text(current, blk["markup"], val)
                if bad:
                    raise ConflictStale("This paragraph changed again after the conflict was recorded, and your choice clashes with the newer text. "
                                        "Nothing was changed. Reopen the paragraph, then edit it or resolve again.")
                val = merged
            elif blk is not None and current is not None and blk["markup"] != current and val is None:
                raise ConflictStale("This paragraph changed again after the conflict was recorded, so it was not deleted. Nothing was changed.")
            if val is None:       # incoming was a deletion
                blocks = [b for b in blocks if b["id"] != c["block_id"]]
            elif blk is None:     # block gone: put it back where it was, with its old style
                old, before = _last_seen(conn, br["head_revision_id"], c["block_id"])
                have = [b["id"] for b in blocks]
                at = next((have.index(i) + 1 for i in reversed(before) if i in have), 0 if old else len(blocks))
                blocks.insert(at, {"id": c["block_id"], "type": old["type"] if old else "paragraph", "level": old.get("level", 0) if old else 0, "markup": val})
            else:
                blk["markup"] = val
            rid = R.commit_revision(conn, br["document_id"], br["id"], [br["head_revision_id"]], user_id, f"Resolved conflict ({choice})", "edit", blocks)
        conn.execute("UPDATE edit_conflicts SET status='resolved', resolved_by=?, resolved_revision_id=? WHERE id=?", (user_id, rid, conflict_id))
        db.audit(conn, user_id, g.case_id, "conflict.resolve", "conflict", conflict_id, rid, choice=choice)
    return {"status": "resolved", "revision_id": rid, "duplicate": False}
