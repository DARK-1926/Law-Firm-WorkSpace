"""The story of one paragraph: who changed it, why, and who approved it. Read only, and only recorded facts.

Every saved version (revision) holds the whole document, and each paragraph keeps its id for life. So the story is:
take every version that led to this copy, compare the paragraph with the version before it, keep the ones that differ."""
import json

from . import blocks as B, client_questions, comments, crypto, revisions as R, visibility as V
from .authz import NotFound, authorize_resource

SAME_SITTING = 10 * 60      # one person's saves this close together on one copy are one change
EDITS = ("edited", "ai", "restored", "conflict_resolved")


def story(conn, user_id, branch_id, block_id) -> dict:
    g = authorize_resource(conn, user_id, "read", "branch", branch_id)
    br = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
    rows = {r["id"]: r for r in conn.execute("SELECT rowid AS n, * FROM revisions WHERE document_id=?", (br["document_id"],))}

    # everything that led to this copy: both parents of a merge, so the person who wrote the words is found
    seen, todo = set(), [br["head_revision_id"]]
    while todo:
        rid = todo.pop()
        if rid not in seen:
            seen.add(rid)
            todo += json.loads(rows[rid]["parent_ids"])

    paragraph = {}          # revision id -> this paragraph in that version, or None
    for rid in seen:
        blocks = crypto.unseal_json(conn, g.case_id, rows[rid]["blocks_enc"])
        paragraph[rid] = next((b for b in blocks if b["id"] == block_id), None)
    if not any(paragraph.values()):
        raise NotFound()

    names = {u["id"]: u["name"] for u in conn.execute("SELECT id, name FROM users")}
    copies = {b["id"]: b["name"] for b in conn.execute("SELECT id, name FROM branches WHERE document_id=?", (br["document_id"],))}
    # "keep the current wording" records an OLDER version here, so the note is checked too
    resolved = {c["resolved_revision_id"] for c in conn.execute("SELECT resolved_revision_id FROM edit_conflicts WHERE document_id=? AND block_id=?",
                                                                  (br["document_id"], block_id))}

    entries, latest_on = [], {}                              # latest_on: copy -> its newest change to this paragraph
    for rid in sorted(seen, key=lambda x: rows[x]["n"]):     # insertion order: a parent is always before its child
        r, parents = rows[rid], json.loads(rows[rid]["parent_ids"])
        if r["kind"] == "version":                           # "Save version": the note explains the writer's own last change, once
            last_change = latest_on.get(r["branch_id"])
            if last_change and last_change["_who"] == r["author_id"]:
                latest_on.pop(r["branch_id"])["reason"].append(r["note"])
            continue
        after = paragraph[rid]
        before = paragraph[parents[0]] if parents else None  # for a merge, parents[0] is the copy it was applied to
        changed = _look(before) != _look(after)

        if r["kind"] == "merge":
            review = _review(conn, g.case_id, rid, block_id, names)
            if review is None or not (changed or review.pop("conflict")):
                continue
            review.pop("conflict", None)
            e = _entry("approved", review["approved_by"], r, copies, before, after)
            e["review"] = review
            e["reason"] = [review["title"]] + ([review["reason"]] if review["reason"] else [])
        elif not changed:
            continue
        else:
            kind = ("imported" if r["kind"] == "import" else "ai" if r["kind"] == "ai" else "restored" if r["kind"] == "restore"
                    else "conflict_resolved" if rid in resolved and r["note"].startswith("Resolved conflict (") else "edited")
            e = _entry(kind, names.get(r["author_id"], "?"), r, copies, before, after)
            e["direct"] = e["copy"] == "main" and kind in EDITS        # changed the official copy without partner approval
            if kind in ("restored", "conflict_resolved"):
                e["reason"] = [r["note"]]
            elif kind == "ai" and V.sees_internal(g.role):             # AI instructions are the firm's own business
                e["reason"] = [_ai_reason(conn, rid, r["note"])]

            last = entries[-1] if entries else None
            if (kind == "edited" and last and last["kind"] == "edited" and last["_who"] == e["_who"] and last["copy"] == e["copy"]
                    and not last["reason"] and e["at"] - last["at"] <= SAME_SITTING):      # a saved version ends the sitting
                last["at"], last["_after"] = e["at"], after
                last["after"] = e["after"]
                continue
        entries.append(e)
        latest_on[r["branch_id"]] = e

    # a sitting that ended where it started changed nothing
    entries = [e for e in entries if not (e["kind"] == "edited" and _look(e["_before"]) == _look(e["_after"]))]
    for e in entries:
        e["diff"] = R.word_diff(e["before"] or "", e["after"] or "")
        del e["_before"], e["_after"], e["_who"]

    if V.sees_internal(g.role):                              # questions to the client are the firm's business
        asked = client_questions.story_entries(conn, g.case_id, br["document_id"], block_id, names, copies)
        if asked:
            entries = sorted(entries + asked, key=lambda e: e["at"])
    head = paragraph[br["head_revision_id"]]
    return {"block_id": block_id, "text": _text(head), "entries": entries,
            "comments": [c for c in comments.list_for_branch(conn, user_id, branch_id) if c["block_id"] == block_id]}


def _look(block):
    """What a reader would notice. Position is left out: a paragraph that only moved has not changed."""
    return None if block is None else (block["markup"], block["type"], block.get("level", 0))


def _text(block):
    return None if block is None else B.plain(block["markup"])


def _entry(kind, by, r, copies, before, after) -> dict:
    return {"kind": kind, "by": by, "at": r["created_at"], "copy": copies.get(r["branch_id"], "?"),
            "before": _text(before), "after": _text(after), "reason": [], "direct": False, "review": None,
            "_before": before, "_after": after, "_who": r["author_id"]}


def _ai_reason(conn, rid, note):
    x = conn.execute("SELECT q.instruction FROM ai_proposals p JOIN ai_requests q ON q.id=p.request_id WHERE p.accepted_revision_id=?", (rid,)).fetchone()
    return x["instruction"] if x else note          # an undone rewrite has no instruction, only its note


def _review(conn, case_id, rid, block_id, names):
    """Who asked, who approved and who applied the review that created this version."""
    m = conn.execute("SELECT m.*, q.title, q.created_by, a.approver_id, a.preview_id FROM merges m "
                     "JOIN review_requests q ON q.id=m.review_id JOIN approvals a ON a.id=m.approval_id WHERE m.revision_id=?", (rid,)).fetchone()
    if not m:
        return None
    p = conn.execute("SELECT conflicts_enc, resolutions_enc FROM merge_previews WHERE id=?", (m["preview_id"],)).fetchone()
    conflict = any(c["block_id"] == block_id for c in crypto.unseal_json(conn, case_id, p["conflicts_enc"]))
    choice = crypto.unseal_json(conn, case_id, p["resolutions_enc"]).get(block_id) or {}
    return {"id": m["review_id"], "title": m["title"], "asked_by": names.get(m["created_by"], "?"), "approved_by": names.get(m["approver_id"], "?"),
            "applied_by": names.get(m["merged_by"], "?"), "reason": choice.get("reason", "") if conflict else "", "conflict": conflict}
