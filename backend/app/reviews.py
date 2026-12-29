"""Review requests, merge previews, approvals bound to exact versions, atomic merge."""
import json
import os

from . import blocks as B, clock, crypto, db, instructions, merge3, revisions as R, visibility as V
from .authz import Forbidden, NotFound, authorize, authorize_resource, require_partner_now

STATES = ("Draft", "In Review", "Changes Requested", "Approved", "Merged")


class Conflict409(Exception):
    """Refused for a stated reason (stale approval, unresolved conflicts, ...). Maps to HTTP 409."""


class StaleApproval(Conflict409):
    """The approval no longer matches what would be merged, and must be cancelled as well as refused."""
    def __init__(self, message, approval_id, reason):
        super().__init__(message)
        self.approval_id, self.reason = approval_id, reason


def _review(conn, rid):
    r = conn.execute("SELECT * FROM review_requests WHERE id=?", (rid,)).fetchone()
    if not r:
        raise NotFound()
    return r


def create_review(conn, user_id, source_branch_id, target_branch_id, title):
    """Source branch is merged INTO target branch."""
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "request_review", "branch", source_branch_id)
        authorize_resource(conn, user_id, "request_review", "branch", target_branch_id)
        s = conn.execute("SELECT * FROM branches WHERE id=?", (source_branch_id,)).fetchone()
        t = conn.execute("SELECT * FROM branches WHERE id=?", (target_branch_id,)).fetchone()
        if s["document_id"] != t["document_id"] or s["id"] == t["id"]:
            raise Conflict409("Branches must be two different branches of the same document.")
        rid = db.new_id("rv")
        now = clock.now()
        conn.execute("INSERT INTO review_requests(id,case_id,document_id,source_branch_id,target_branch_id,title,state,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (rid, g.case_id, s["document_id"], s["id"], t["id"], title[:200], "Draft", user_id, now, now))
        db.audit(conn, user_id, g.case_id, "review.create", "review", rid)
    return rid


def submit_for_review(conn, user_id, review_id):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "request_review", "review", review_id)
        r = _review(conn, review_id)
        if r["state"] in ("Draft", "Changes Requested"):
            conn.execute("UPDATE review_requests SET state='In Review', updated_at=? WHERE id=?", (clock.now(), review_id))
            db.audit(conn, user_id, g.case_id, "review.submit", "review", review_id)
        elif r["state"] not in ("In Review",):
            raise Conflict409(f"Review is {r['state']}.")


def review_comment(conn, user_id, review_id, body, kind="comment", internal=None):
    """kind='changes' = request changes (reviewers and partners)."""
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "request_changes" if kind == "changes" else "comment", "review", review_id)
        r = _review(conn, review_id)
        if r["state"] == "Merged":
            raise Conflict409("Review is already merged.")
        if not body.strip():
            raise ValueError("Write a comment first.")
        internal = V.internal_to_write(g.role, internal)
        conn.execute("INSERT INTO review_comments(review_id,author_id,kind,body,ts,internal) VALUES(?,?,?,?,?,?)", (review_id, user_id, kind, body[:2000], clock.now(), internal))
        if kind == "changes":
            conn.execute("UPDATE review_requests SET state='Changes Requested', updated_at=? WHERE id=?", (clock.now(), review_id))
            conn.execute("UPDATE approvals SET status='superseded', reason='changes requested' WHERE review_id=? AND status='valid'", (review_id,))
            conn.execute("UPDATE merge_previews SET superseded_at=? WHERE review_id=? AND superseded_at IS NULL", (clock.now(), review_id))   # the author must prepare a fresh preview
        db.audit(conn, user_id, g.case_id, "review." + kind, "review", review_id, internal=internal)


def _heads(conn, r):
    s = conn.execute("SELECT head_revision_id FROM branches WHERE id=?", (r["source_branch_id"],)).fetchone()["head_revision_id"]
    t = conn.execute("SELECT head_revision_id FROM branches WHERE id=?", (r["target_branch_id"],)).fetchone()["head_revision_id"]
    return t, s


def _apply_resolutions(merge, resolutions):
    """Returns (final_blocks, unresolved_conflict_ids)."""
    final, unresolved = [], []
    cmap = {c["block_id"]: c for c in merge["conflicts"]}
    for b in merge["blocks"]:
        c = cmap.get(b["id"])
        if not c:
            final.append(b); continue
        res = resolutions.get(b["id"])
        if not res or not (res.get("reason") or "").strip():
            unresolved.append(b["id"]); final.append(b); continue
        choice = res.get("choice")
        pick = c["ours"] if choice == "ours" else c["theirs"] if choice == "theirs" else None
        if choice == "custom":
            base_blk = c["ours"] or c["theirs"]
            if not isinstance(res.get("text"), str) or not B.balanced(res["text"]) or not B.plain(res["text"]).strip():
                unresolved.append(b["id"]); final.append(b); continue
            final.append({**base_blk, "markup": res["text"]})
        elif choice in ("ours", "theirs"):
            if pick is not None:
                final.append(pick)           # None = that side deleted the block
        else:
            unresolved.append(b["id"]); final.append(b)
    # conflicts for blocks absent from merged list cannot occur (placeholders are always in merge["blocks"])
    return final, unresolved


def _compute(conn, case_id, r, resolutions):
    t_rev, s_rev = _heads(conn, r)
    base = R.best_common_ancestor(conn, t_rev, s_rev)
    m = merge3.merge_documents(R.load_blocks(conn, base), R.load_blocks(conn, t_rev), R.load_blocks(conn, s_rev))
    final, unresolved = _apply_resolutions(m, resolutions)
    return base, t_rev, s_rev, m, final, unresolved


def _open_comments(conn, document_id, block_ids):
    """Still-open comments on the paragraphs in conflict (any branch of this document), so nobody merges past them unseen."""
    out = {}
    for c in conn.execute("SELECT c.*, u.name AS author, b.name AS bname FROM comments c LEFT JOIN users u ON u.id=c.author_id "
                          "LEFT JOIN branches b ON b.id=c.branch_id WHERE c.document_id=? AND c.state='open' AND c.parent_id IS NULL ORDER BY c.created_at", (document_id,)):
        if c["block_id"] in block_ids:
            out.setdefault(c["block_id"], []).append({"id": c["id"], "author": c["author"] or "?", "body": c["body"], "quote": c["quote"], "branch": c["bname"]})
    return out


def _open_conflicts(conn, r):
    """Unresolved live-editing conflicts on either draft. Neither version is final until someone chooses."""
    names = {b: conn.execute("SELECT name FROM branches WHERE id=?", (b,)).fetchone()["name"] for b in (r["source_branch_id"], r["target_branch_id"])}
    rows = conn.execute("SELECT id,branch_id,block_id,kind FROM edit_conflicts WHERE status='open' AND branch_id IN (?,?)", tuple(names)).fetchall()
    return [{"id": x["id"], "branch_id": x["branch_id"], "branch": names[x["branch_id"]], "block_id": x["block_id"], "kind": x["kind"]} for x in rows]


def _refuse_open_conflicts(conn, r):
    oc = _open_conflicts(conn, r)
    if oc:
        raise Conflict409(f"Draft '{oc[0]['branch']}' still has an unresolved editing conflict. Resolve it in the editor, then prepare a fresh preview.")


def _review_of_changes(conn, case_id, r, p, final, conflicts):
    """What merging would do to the target draft: every added, removed, changed or moved paragraph, and every
    paragraph whose wording was combined from both drafts (the approver should read those as new wording)."""
    base, ours, theirs = (R.load_blocks(conn, p[k]) for k in ("base_rev", "ours_rev", "theirs_rev"))
    changes = R.compare_blocks(ours, final)["changes"]
    changes.sort(key=lambda c: {"removed": 0, "changed": 1, "added": 2, "moved": 3}[c["status"]])
    bm, om, tm, fm = ({b["id"]: b["markup"] for b in l} for l in (base, ours, theirs, final))
    conflicted = {c["block_id"] for c in conflicts}
    combined = [{"block_id": i, "base": bm.get(i), "ours": om.get(i), "theirs": tm.get(i), "result": fm[i]}
                for i in merge3.merge_documents(base, ours, theirs)["auto_merged"] if i in fm and i not in conflicted]
    oc = _open_comments(conn, r["document_id"], {c["block_id"] for c in changes})
    for c in changes:
        c["open_comments"] = oc.get(c["block_id"], [])
    return changes, combined


def _outdated_choices(conn, case_id, review_id, conflicts, resolutions):
    """A choice was made while looking at two particular wordings. If either has changed, it no longer counts."""
    sides = lambda c: tuple((c[k] or {}).get("markup") for k in ("ours", "theirs"))
    earlier = [crypto.unseal_json(conn, case_id, p["conflicts_enc"]) for p in
               conn.execute("SELECT conflicts_enc FROM merge_previews WHERE review_id=? ORDER BY rowid DESC", (review_id,))]
    out = set()
    for c in conflicts:
        if c["block_id"] not in resolutions:
            continue
        seen = next((x for conf in earlier for x in conf if x["block_id"] == c["block_id"]), None)
        if seen is not None and sides(seen) != sides(c):
            out.add(c["block_id"])
    return out


def _label(conn, rev_id):
    """'version #3 of main', the same numbering the History tab shows."""
    x = conn.execute("SELECT r.seq, b.name FROM revisions r JOIN branches b ON b.id=r.branch_id WHERE r.id=?", (rev_id,)).fetchone()
    return f"version #{x['seq']} of {x['name']}" if x else rev_id[:14]


def create_preview(conn, user_id, review_id, resolutions=None):
    """(Re)generate the preview from the CURRENT heads. Any earlier preview/approval becomes superseded."""
    resolutions = resolutions or {}
    for v in resolutions.values():
        if not isinstance(v, dict) or any(v.get(k) is not None and not isinstance(v[k], str) for k in ("choice", "reason", "text")):
            raise ValueError("Each choice needs a text value for choice, reason and wording.")
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "edit", "review", review_id)
        r = _review(conn, review_id)
        if r["state"] == "Merged":
            raise Conflict409("Review is already merged.")
        try:
            base, t_rev, s_rev, m, final, unresolved = _compute(conn, g.case_id, r, resolutions)
        except R.NoCleanBase as e:
            raise Conflict409(str(e))
        now = clock.now()
        dropped = _outdated_choices(conn, g.case_id, review_id, m["conflicts"], resolutions)
        if dropped:
            resolutions = {k: v for k, v in resolutions.items() if k not in dropped}
            final, unresolved = _apply_resolutions(m, resolutions)
            m["warnings"].append("The wording of a conflicting clause changed since you chose, so choose again for that clause.")
        oc = _open_comments(conn, r["document_id"], {c["block_id"] for c in m["conflicts"]})
        for c in m["conflicts"]:
            c["open_comments"] = oc.get(c["block_id"], [])
        resolutions = {k: dict(v) for k, v in resolutions.items() if isinstance(v, dict)}
        for k, v in resolutions.items():                      # server-side record: which open comments existed when this wording was chosen
            v["open_comments"] = [x["id"] for x in oc.get(k, [])]
        conn.execute("UPDATE merge_previews SET superseded_at=? WHERE review_id=? AND superseded_at IS NULL", (now, review_id))
        conn.execute("UPDATE approvals SET status='superseded', reason='a new preview was generated' WHERE review_id=? AND status='valid'", (review_id,))
        if r["state"] == "Approved":
            conn.execute("UPDATE review_requests SET state='In Review', updated_at=? WHERE id=?", (now, review_id))
        pid = db.new_id("pv")
        enc = lambda v: crypto.seal_json(conn, g.case_id, v)
        conn.execute("INSERT INTO merge_previews(id,review_id,base_rev,ours_rev,theirs_rev,merged_enc,merged_hash,conflicts_enc,resolutions_enc,warnings,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     (pid, review_id, base, t_rev, s_rev, enc(final), B.doc_hash(final), enc(m["conflicts"]), enc(resolutions),
                      json.dumps(m["warnings"]), user_id, now))
        db.audit(conn, user_id, g.case_id, "merge.preview", "review", review_id, None, preview=pid, base=base, ours=t_rev, theirs=s_rev, unresolved=len(unresolved))
    return pid


def get_preview(conn, user_id, review_id):
    g = authorize_resource(conn, user_id, "read", "review", review_id)
    r = _review(conn, review_id)
    p = conn.execute("SELECT * FROM merge_previews WHERE review_id=? AND superseded_at IS NULL ORDER BY created_at DESC LIMIT 1", (review_id,)).fetchone()
    t_rev, s_rev = _heads(conn, r)
    if not p:
        return None
    u = lambda x: crypto.unseal_json(conn, g.case_id, x)
    resolutions = u(p["resolutions_enc"])
    conflicts = u(p["conflicts_enc"])
    final = u(p["merged_enc"])
    _, unresolved = _apply_resolutions({"blocks": final, "conflicts": conflicts}, resolutions)
    changes, combined = _review_of_changes(conn, g.case_id, r, p, final, conflicts)
    flags = V.comment_flags(conn, g.case_id)
    for c in changes + conflicts:
        c["open_comments"] = V.shown(flags, g.role, c.get("open_comments", []))
    for v in resolutions.values():
        v["open_comments"] = V.shown_ids(flags, g.role, v.get("open_comments", []))
    # the client's instructions against the combined text, which is what approving would save
    asked = instructions.check(conn, g.case_id, final, unresolved, r["document_id"]) if V.sees_internal(g.role) else []
    return {"instruction_check": asked, "base_label": _label(conn, p["base_rev"]), "changes": changes, "target_changes": R.compare_blocks(R.load_blocks(conn, p["base_rev"]), R.load_blocks(conn, p["ours_rev"]))["changes"], "combined": combined, "open_conflicts": _open_conflicts(conn, r), "id": p["id"], "base_rev": p["base_rev"], "ours_rev": p["ours_rev"], "theirs_rev": p["theirs_rev"],
            "stale": (p["ours_rev"], p["theirs_rev"]) != (t_rev, s_rev), "merged_hash": p["merged_hash"], "blocks": final,
            "conflicts": conflicts, "resolutions": resolutions, "unresolved": unresolved, "warnings": json.loads(p["warnings"])}


def approve(conn, user_id, review_id, preview_id, idem_key=None):
    """Partner approval of ONE preview: binds (target head, source head, merged text hash)."""
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "approve", "review", review_id)
        require_partner_now(conn, user_id, g.case_id)
        r = _review(conn, review_id)
        if r["state"] == "Merged":
            raise Conflict409("Review is already merged.")
        p = conn.execute("SELECT * FROM merge_previews WHERE id=? AND review_id=?", (preview_id, review_id)).fetchone()
        if not p or p["superseded_at"] is not None:
            raise Conflict409("That preview is out of date. Generate a fresh preview and review it.")
        t_rev, s_rev = _heads(conn, r)
        if (p["ours_rev"], p["theirs_rev"]) != (t_rev, s_rev):
            raise Conflict409("A branch changed after this preview was made. Generate a fresh preview.")
        _refuse_open_conflicts(conn, r)
        existing = conn.execute("SELECT id FROM approvals WHERE review_id=? AND preview_id=? AND approver_id=? AND status='valid'", (review_id, preview_id, user_id)).fetchone()
        if existing:
            return existing["id"]                      # repeated approve request: once only
        if r["state"] != "In Review":
            raise Conflict409({"Draft": "Submit the review first (Draft reviews cannot be approved).",
                               "Changes Requested": "Changes were requested. The author must resubmit, and you must approve a fresh preview."}.get(
                r["state"], f"A review that is '{r['state']}' cannot be approved."))
        u = lambda x: crypto.unseal_json(conn, g.case_id, x)
        final, unresolved = _apply_resolutions({"blocks": u(p["merged_enc"]), "conflicts": u(p["conflicts_enc"])}, u(p["resolutions_enc"]))
        if unresolved:
            raise Conflict409("Resolve every conflict (with a reason) before approving.")
        if B.doc_hash(final) != p["merged_hash"]:
            raise Conflict409("Preview content does not match its fingerprint.")
        conn.execute("UPDATE approvals SET status='superseded', reason='replaced by newer approval' WHERE review_id=? AND status='valid'", (review_id,))
        aid = db.new_id("ap")
        conn.execute("INSERT INTO approvals(id,review_id,preview_id,approver_id,target_rev,source_rev,base_rev,merged_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                     (aid, review_id, preview_id, user_id, t_rev, s_rev, p["base_rev"], p["merged_hash"], clock.now()))
        conn.execute("UPDATE review_requests SET state='Approved', updated_at=? WHERE id=?", (clock.now(), review_id))
        db.audit(conn, user_id, g.case_id, "review.approve", "review", review_id, None, approval=aid, merged_hash=p["merged_hash"][:16], target_rev=t_rev, source_rev=s_rev)
    return aid


def merge(conn, user_id, review_id, idem_key=None):
    try:
        return _merge(conn, user_id, review_id, idem_key)
    except Conflict409 as e:          # the attempt was rolled back, so write its refusal on its own
        with db.tx(conn):
            g = authorize_resource(conn, user_id, "read", "review", review_id)
            if isinstance(e, StaleApproval):      # raising inside the merge undid everything there, so cancel it here
                conn.execute("UPDATE approvals SET status='superseded', reason=? WHERE id=? AND status='valid'", (e.reason, e.approval_id))
                conn.execute("UPDATE review_requests SET state='In Review', updated_at=? WHERE id=? AND state='Approved' "
                             "AND NOT EXISTS (SELECT 1 FROM approvals WHERE review_id=? AND status='valid')", (clock.now(), review_id, review_id))
            db.audit(conn, user_id, g.case_id, "review.merge_refused", "review", review_id, None, why=str(e)[:200])
        raise


def _merge(conn, user_id, review_id, idem_key=None):
    """ONE transaction: merged revision + branch head + merge record + approval used + review Merged + audit.
    Everything is re-verified inside the transaction (heads, hash, approver's CURRENT partner access)."""
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "merge", "review", review_id)
        r = _review(conn, review_id)
        done = conn.execute("SELECT * FROM merges WHERE review_id=?", (review_id,)).fetchone()
        if done:
            return {"revision_id": done["revision_id"], "duplicate": True, "base_rev": done["base_rev"]}
        if r["state"] != "Approved":
            raise Conflict409(f"Review is '{r['state']}', not Approved. A fresh approval is needed.")
        a = conn.execute("SELECT * FROM approvals WHERE review_id=? AND status='valid' ORDER BY created_at DESC LIMIT 1", (review_id,)).fetchone()
        if not a:
            raise Conflict409("There is no valid approval. Generate a fresh preview and get approval again.")
        t_rev, s_rev = _heads(conn, r)
        if (a["target_rev"], a["source_rev"]) != (t_rev, s_rev):
            raise StaleApproval("A branch changed after approval. The old approval cannot merge the new content.", a["id"], "a branch changed after approval")
        _refuse_open_conflicts(conn, r)
        try:
            require_partner_now(conn, a["approver_id"], g.case_id)      # approver must STILL be a partner with access
        except Exception:
            raise Conflict409("The approving partner no longer has partner access to this case; approval is void.")
        p = conn.execute("SELECT * FROM merge_previews WHERE id=?", (a["preview_id"],)).fetchone()
        u = lambda x: crypto.unseal_json(conn, g.case_id, x)
        resolutions = u(p["resolutions_enc"])
        base, _, _, m, final, unresolved = _compute(conn, g.case_id, r, resolutions)   # re-derive from history
        if unresolved or B.doc_hash(final) != a["merged_hash"] or base != a["base_rev"]:
            raise StaleApproval("The combined text differs from the text that was approved.", a["id"], "merged text differs from approved text")
        rid = R.commit_revision(conn, r["document_id"], r["target_branch_id"], [t_rev, s_rev], user_id,
                                f"Merged review: {r['title']}", "merge", final, skip_review=review_id)
        if os.environ.get("MERGE_FAILPOINT") == "after_revision":
            raise RuntimeError("failpoint after revision")
        if os.environ.get("MERGE_FAILPOINT") == "crash_after_revision":
            os._exit(3)                                  # simulates the process dying mid-transaction
        mid = db.new_id("mg")
        conn.execute("INSERT INTO merges(id,review_id,revision_id,approval_id,base_rev,target_rev,source_rev,merged_by,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                     (mid, review_id, rid, a["id"], base, t_rev, s_rev, user_id, clock.now()))
        conn.execute("UPDATE approvals SET status='used' WHERE id=?", (a["id"],))
        conn.execute("UPDATE review_requests SET state='Merged', updated_at=? WHERE id=?", (clock.now(), review_id))
        db.audit(conn, user_id, g.case_id, "review.merge", "review", review_id, rid, base=base, target_rev=t_rev, source_rev=s_rev, approval=a["id"],
                 resolved_conflicts=[{"block_id": k, "choice": v.get("choice"), "open_comments": v.get("open_comments", [])} for k, v in resolutions.items()])
    return {"revision_id": rid, "duplicate": False, "base_rev": base}


def review_detail(conn, user_id, review_id):
    g = authorize_resource(conn, user_id, "read", "review", review_id)
    r = _review(conn, review_id)
    name = lambda i: (conn.execute("SELECT name FROM users WHERE id=?", (i,)).fetchone() or {"name": i})["name"]
    bn = lambda i: conn.execute("SELECT name FROM branches WHERE id=?", (i,)).fetchone()["name"]
    t_rev, s_rev = _heads(conn, r)
    apps = [dict(id=a["id"], approver=name(a["approver_id"]), target_rev=a["target_rev"], source_rev=a["source_rev"], base_rev=a["base_rev"],
                 merged_hash=a["merged_hash"][:12], status=a["status"], reason=a["reason"], created_at=a["created_at"])
            for a in conn.execute("SELECT * FROM approvals WHERE review_id=? ORDER BY created_at", (review_id,))]
    cm = [dict(author=name(c["author_id"]), kind=c["kind"], body=c["body"], ts=c["ts"], internal=bool(c["internal"]))
          for c in conn.execute("SELECT * FROM review_comments WHERE review_id=? ORDER BY id", (review_id,))
          if V.sees_internal(g.role) or not c["internal"]]
    mg = conn.execute("SELECT * FROM merges WHERE review_id=?", (review_id,)).fetchone()
    decisions = []
    if mg:      # keep the conflicts, the chosen wording and the reasons readable after the merge
        p = conn.execute("SELECT p.* FROM merge_previews p JOIN approvals a ON a.preview_id=p.id WHERE a.id=?", (mg["approval_id"],)).fetchone()
        chosen = crypto.unseal_json(conn, g.case_id, p["resolutions_enc"])
        for c in crypto.unseal_json(conn, g.case_id, p["conflicts_enc"]):
            x = chosen.get(c["block_id"], {})
            decisions.append({"block_id": c["block_id"], "ours": (c["ours"] or {}).get("markup"), "theirs": (c["theirs"] or {}).get("markup"),
                              "choice": x.get("choice"), "reason": x.get("reason", ""), "open_comments": V.shown(V.comment_flags(conn, g.case_id), g.role, c.get("open_comments", []))})
    withdrawn = (r["state"] != "Merged"
                 and conn.execute("SELECT 1 FROM merge_previews WHERE review_id=?", (review_id,)).fetchone() is not None
                 and conn.execute("SELECT 1 FROM merge_previews WHERE review_id=? AND superseded_at IS NULL", (review_id,)).fetchone() is None)
    return {"id": r["id"], "case_id": r["case_id"], "document_id": r["document_id"], "title": r["title"], "state": r["state"],
            "document_title": conn.execute("SELECT title FROM documents WHERE id=?", (r["document_id"],)).fetchone()["title"],
            "source_branch": {"id": r["source_branch_id"], "name": bn(r["source_branch_id"]), "head": s_rev},
            "target_branch": {"id": r["target_branch_id"], "name": bn(r["target_branch_id"]), "head": t_rev},
            "created_by": name(r["created_by"]), "approvals": apps, "comments": cm,
            "merge": {**dict(mg), "base_label": _label(conn, mg["base_rev"])} if mg else None, "decisions": decisions,
            "preview_withdrawn": withdrawn, "my_role": g.role}
