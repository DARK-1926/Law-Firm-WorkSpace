"""Task 04: immutable revisions, restore, three-way clause merge, conflicts, approval binding, atomic merge, idempotency."""
import json
import os
import subprocess
import sys
import time

import pytest

from app import db, revisions as R
from app.blocks import plain
from conftest import A
from helpers import block, edit, head, mkbranch, new_op, text_of


def setup_branches(env, users):
    """Arjun and Nisha both branch from the same saved draft and change the three clauses as in the assignment table."""
    did, main, _ = env.ids["agreement_doc"]
    ba = mkbranch(users["arjun"], env, "arjun-draft")
    bn = mkbranch(users["nisha"], env, "nisha-draft")
    d1 = block(users["arjun"], ba, "This agreement takes effect on 15 June 2027")
    edit(users["arjun"], ba, d1["id"], d1["markup"].replace("15 June 2027", "1 July 2027"))
    c1 = block(users["arjun"], ba, "The Seller")
    edit(users["arjun"], ba, c1["id"], c1["markup"].replace("INR 3,000,000", "INR 4,000,000"))
    c2 = block(users["nisha"], bn, "The Seller")
    edit(users["nisha"], bn, c2["id"], c2["markup"].replace("INR 3,000,000", "INR 5,000,000"))
    conf = block(users["nisha"], bn, "Each party shall protect")
    r = users["nisha"].post(f"/api/branches/{bn}/ops", {"op": new_op(inserts=[{"block": {"id": "b_notice_30", "type": "paragraph", "level": 0,
                            "markup": "Either party may end this agreement with 30 days notice."}, "after_id": conf["id"]}])})
    assert r.status_code == 200
    return main, ba, bn


def make_review(env, users, ba, bn, title="Liability and notice"):
    rid = users["arjun"].post("/api/reviews", {"source_branch_id": bn, "target_branch_id": ba, "title": title}).json()["id"]
    assert users["arjun"].post(f"/api/reviews/{rid}/submit").status_code == 200
    return rid


def resolve_all(env, users, rid, who="arjun", choice="theirs"):
    pv = users[who].post(f"/api/reviews/{rid}/preview", {"resolutions": {}}).json()
    res = {c["block_id"]: {"choice": choice, "reason": "Client instruction of 19 June prefers the higher cap"} for c in pv["conflicts"]}
    return users[who].post(f"/api/reviews/{rid}/preview", {"resolutions": res}).json()


# ---------------------------------------------------------------- immutable revisions
def test_revisions_immutable_and_restore_creates_new_revision(env, users, conn):
    did, bid, first = env.ids["agreement_doc"]
    u = users["arjun"]
    cap = block(u, bid, "The Seller")
    r2 = edit(u, bid, cap["id"], cap["markup"].replace("3,000,000", "4,000,000"), note="draft 2")["revision_id"]
    r3 = u.post(f"/api/branches/{bid}/restore", {"revision_id": first}).json()["revision_id"]
    hist = u.get(f"/api/branches/{bid}/history").json()
    assert [h["id"] for h in hist][:3] == [r3, r2, first]
    assert "3,000,000" in plain(next(b for b in R.load_blocks(conn, first) if b["id"] == cap["id"])["markup"])
    assert "4,000,000" in plain(next(b for b in R.load_blocks(conn, r2) if b["id"] == cap["id"])["markup"])
    assert hist[0]["kind"] == "restore" and hist[1]["author"] == "Arjun Rao" and hist[1]["parents"] == [first]
    with pytest.raises(Exception):
        conn.execute("UPDATE revisions SET note='tamper' WHERE id=?", (first,))
    with pytest.raises(Exception):
        conn.execute("DELETE FROM revisions WHERE id=?", (r2,))


def test_branch_is_separate_until_merged(env, users):
    did, main, _ = env.ids["agreement_doc"]
    b = mkbranch(users["arjun"], env, "side")
    c = block(users["arjun"], b, "The Seller")
    edit(users["arjun"], b, c["id"], c["markup"].replace("3,000,000", "9,000,000"))
    assert "9,000,000" not in text_of(users["maya"], main)
    assert "9,000,000" in text_of(users["maya"], b)


# ---------------------------------------------------------------- merge engine
def test_three_way_merge_combines_and_flags_conflict(env, users):
    main, ba, bn = setup_branches(env, users)
    rid = make_review(env, users, ba, bn)
    pv = users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": {}}).json()
    assert len(pv["conflicts"]) == 1 and pv["conflicts"][0]["kind"] == "both_edited"
    assert "INR 4,000,000" in plain(pv["conflicts"][0]["ours"]["markup"]) and "INR 5,000,000" in plain(pv["conflicts"][0]["theirs"]["markup"])
    text = "\n".join(plain(b["markup"]) for b in pv["blocks"])
    assert "1 July 2027" in text and "30 days notice" in text           # both non-clashing changes kept
    assert pv["base_rev"] == users["arjun"].get(f"/api/branches/{main}").json()["revision_id"]   # shared starting copy
    # approval refused while a conflict is open
    assert users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 409


def test_conflict_needs_reason_and_records_choice(env, users):
    main, ba, bn = setup_branches(env, users)
    rid = make_review(env, users, ba, bn)
    pv = users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": {}}).json()
    bid = pv["conflicts"][0]["block_id"]
    pv2 = users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": {bid: {"choice": "ours", "reason": "   "}}}).json()
    assert pv2["unresolved"] == [bid]                                    # blank reason does not count
    pv3 = users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": {bid: {"choice": "custom", "text": "The Seller’s liability shall not exceed INR 4,500,000.", "reason": "Compromise agreed on call"}}}).json()
    assert pv3["unresolved"] == [] and pv3["resolutions"][bid]["reason"] == "Compromise agreed on call"
    assert any("4,500,000" in plain(b["markup"]) for b in pv3["blocks"])


def test_move_clause_and_delete_commented_paragraph(env, users):
    did, main, _ = env.ids["agreement_doc"]
    ba, bn = mkbranch(users["arjun"], env, "a"), mkbranch(users["nisha"], env, "n")
    conf = block(users["arjun"], ba, "Each party shall protect")
    cm = users["kabir"].post(f"/api/branches/{ba}/comments", {"block_id": conf["id"], "body": "Check the three-year period"}).json()["id"]
    # Arjun moves the liability heading+text to the end; Nisha deletes the commented confidentiality paragraph
    hs = [b for b in head(users["arjun"], ba)["blocks"]]
    last = hs[-1]["id"]
    r = users["arjun"].post(f"/api/branches/{ba}/ops", {"op": new_op(moves=[{"block_id": block(users["arjun"], ba, "2. Liability")["id"], "after_id": last}])})
    assert r.status_code == 200
    r = users["nisha"].post(f"/api/branches/{bn}/ops", {"op": new_op(deletes=[{"block_id": conf["id"], "base": conf["markup"]}])})
    assert r.status_code == 200
    rid = make_review(env, users, ba, bn, "move + delete")
    pv = users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": {}}).json()
    ids = [b["id"] for b in pv["blocks"]]
    assert conf["id"] not in ids                                          # deletion accepted (other side did not touch it)
    assert ids[-1] == block(users["arjun"], ba, "2. Liability")["id"]     # move kept
    # the comment survives the deletion and is marked unresolved on the branch that deleted it
    on_n = [c for c in users["maya"].get(f"/api/branches/{bn}").json()["comments"] if c["id"] == cm][0]
    assert on_n["location"] == "unresolved" and on_n["quote"].startswith("Each party shall protect")
    on_a = [c for c in users["maya"].get(f"/api/branches/{ba}").json()["comments"] if c["id"] == cm][0]
    assert on_a["location"] == "attached"


def test_edit_vs_delete_is_a_conflict(env, users):
    ba, bn = mkbranch(users["arjun"], env, "a"), mkbranch(users["nisha"], env, "n")
    conf = block(users["arjun"], ba, "Each party shall protect")
    edit(users["arjun"], ba, conf["id"], conf["markup"].replace("three years", "five years"))
    users["nisha"].post(f"/api/branches/{bn}/ops", {"op": new_op(deletes=[{"block_id": conf["id"], "base": conf["markup"]}])})
    rid = make_review(env, users, ba, bn)
    pv = users["arjun"].post(f"/api/reviews/{rid}/preview", {}).json()
    assert [c["kind"] for c in pv["conflicts"]] == ["edit_vs_delete"]


# ---------------------------------------------------------------- approval binding
def test_full_review_flow_old_approval_rejected_after_branch_change(env, users):
    main, ba, bn = setup_branches(env, users)
    rid = make_review(env, users, ba, bn)
    pv = resolve_all(env, users, rid)
    assert users["kabir"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 403
    assert users["arjun"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 403   # editors cannot approve
    assert users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 200
    d = users["maya"].get(f"/api/reviews/{rid}").json()
    assert d["state"] == "Approved" and d["approvals"][0]["target_rev"] == pv["ours_rev"] and d["approvals"][0]["source_rev"] == pv["theirs_rev"]
    # change ONE branch after approval
    c = block(users["nisha"], bn, "Either party may end")
    edit(users["nisha"], bn, c["id"], c["markup"].replace("30 days", "45 days"))
    d = users["maya"].get(f"/api/reviews/{rid}").json()
    assert d["state"] == "In Review" and d["approvals"][0]["status"] == "superseded"          # earlier approval kept in history
    r = users["arjun"].post(f"/api/reviews/{rid}/merge")
    assert r.status_code == 409
    # approving the old preview again is refused too
    assert users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 409
    # fresh preview, resolve, fresh approval, merge
    pv2 = resolve_all(env, users, rid)
    assert pv2["id"] != pv["id"] and any("45 days" in plain(b["markup"]) for b in pv2["blocks"])
    assert users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv2["id"]}).status_code == 200
    m = users["arjun"].post(f"/api/reviews/{rid}/merge")
    assert m.status_code == 200 and not m.json()["duplicate"]
    d = users["maya"].get(f"/api/reviews/{rid}").json()
    assert d["state"] == "Merged" and len(d["approvals"]) == 2
    rev = users["maya"].get(f"/api/revisions/{m.json()['revision_id']}").json()
    assert any("45 days" in plain(b["markup"]) for b in rev["blocks"])
    assert users["maya"].get(f"/api/reviews/{rid}/export").status_code == 200


def test_wording_changes_but_neither_branch_changes_blocks_old_approval(env, users):
    """Question 8: the preview text is edited (new resolution) -> old approval is superseded."""
    main, ba, bn = setup_branches(env, users)
    rid = make_review(env, users, ba, bn)
    pv = resolve_all(env, users, rid)
    assert users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 200
    cid = pv["conflicts"][0]["block_id"]
    pv2 = users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": {cid: {"choice": "custom", "text": "The Seller’s liability is INR 4,800,000.", "reason": "new wording"}}}).json()
    assert pv2["merged_hash"] != pv["merged_hash"]
    assert users["arjun"].post(f"/api/reviews/{rid}/merge").status_code == 409
    d = users["maya"].get(f"/api/reviews/{rid}").json()
    assert d["approvals"][0]["status"] == "superseded" and d["state"] == "In Review"


def test_merge_requires_current_partner_approver(env, users):
    main, ba, bn = setup_branches(env, users)
    rid = make_review(env, users, ba, bn)
    pv = resolve_all(env, users, rid)
    users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]})
    # demote Maya on the case (second partner would normally exist) -> directly in DB since API protects the last partner
    c = db.connect(); c.execute("UPDATE memberships SET role='editor' WHERE user_id='A-PARTNER' AND case_id=?", (A,)); c.close()
    r = users["arjun"].post(f"/api/reviews/{rid}/merge")
    assert r.status_code == 409 and "partner" in r.json()["detail"]


def test_repeat_approve_and_merge_do_nothing_twice(env, users, conn):
    main, ba, bn = setup_branches(env, users)
    rid = make_review(env, users, ba, bn)
    pv = resolve_all(env, users, rid)
    a1 = users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}, headers={"Idempotency-Key": "k1"}).json()["approval_id"]
    a2 = users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}, headers={"Idempotency-Key": "k1"}).json()["approval_id"]
    assert a1 == a2 and conn.execute("SELECT COUNT(*) c FROM approvals").fetchone()["c"] == 1
    m1 = users["arjun"].post(f"/api/reviews/{rid}/merge").json()
    m2 = users["arjun"].post(f"/api/reviews/{rid}/merge").json()
    assert m1["revision_id"] == m2["revision_id"] and m2["duplicate"] is True
    assert conn.execute("SELECT COUNT(*) c FROM merges").fetchone()["c"] == 1
    assert conn.execute("SELECT COUNT(*) c FROM revisions WHERE kind='merge'").fetchone()["c"] == 1
    # merged revision records BOTH input drafts
    parents = json.loads(conn.execute("SELECT parent_ids FROM revisions WHERE id=?", (m1["revision_id"],)).fetchone()["parent_ids"])
    assert parents == [pv["ours_rev"], pv["theirs_rev"]]


def test_second_merge_finds_new_shared_start_and_does_not_reapply(env, users):
    main, ba, bn = setup_branches(env, users)
    rid = make_review(env, users, ba, bn)
    pv = resolve_all(env, users, rid)
    users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]})
    m = users["arjun"].post(f"/api/reviews/{rid}/merge").json()
    first_base = m["base_rev"]
    # more edits on both, then merge the same branches again
    c = block(users["nisha"], bn, "Either party may end")
    edit(users["nisha"], bn, c["id"], c["markup"].replace("30 days", "60 days"))
    d = block(users["arjun"], ba, "This agreement takes effect")
    edit(users["arjun"], ba, d["id"], d["markup"].replace("1 July 2027", "15 July 2027"))
    rid2 = make_review(env, users, ba, bn, "round 2")
    pv2 = users["arjun"].post(f"/api/reviews/{rid2}/preview", {}).json()
    assert pv2["base_rev"] != first_base                           # the shared start moved forward (it is Nisha's earlier head)
    assert pv2["base_rev"] == pv["theirs_rev"]
    assert pv2["conflicts"] == []                                   # old liability conflict is NOT re-opened / re-applied
    txt = "\n".join(plain(b["markup"]) for b in pv2["blocks"])
    assert "60 days" in txt and "15 July 2027" in txt and txt.count("30 days") == 0


def test_no_clean_base_stops_with_explanation(env, users, conn):
    did, main, _ = env.ids["agreement_doc"]
    other = users["maya"].post(f"/api/documents/{did}/branches", {"name": "x", "from_branch_id": main}).json()["id"]
    # a branch whose history is unrelated: craft a second root revision by importing the same file again
    d2, b2, r2 = users["arjun"].post(f"/api/files/{env.ids['01_acquisition_agreement_v1.docx']['file_id']}/import", {"name": "second copy"}).json().values()
    with pytest.raises(R.NoCleanBase):
        R.best_common_ancestor(conn, env.ids["agreement_doc"][2], r2)


def test_reviewer_can_request_changes_but_not_edit_or_merge(env, users):
    main, ba, bn = setup_branches(env, users)
    rid = make_review(env, users, ba, bn)
    assert users["kabir"].post(f"/api/reviews/{rid}/comments", {"body": "Please justify the cap", "kind": "changes"}).status_code == 200
    assert users["maya"].get(f"/api/reviews/{rid}").json()["state"] == "Changes Requested"
    assert users["kabir"].post("/api/reviews", {"source_branch_id": bn, "target_branch_id": ba, "title": "x"}).status_code == 403
    assert users["kabir"].post(f"/api/reviews/{rid}/merge").status_code == 403
    assert users["leena"].get(f"/api/reviews/{rid}").status_code == 404


# ---------------------------------------------------------------- atomic merge / restart
def test_merge_failure_inside_transaction_rolls_everything_back(env, users, conn, monkeypatch):
    main, ba, bn = setup_branches(env, users)
    rid = make_review(env, users, ba, bn)
    pv = resolve_all(env, users, rid)
    users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]})
    before = (conn.execute("SELECT COUNT(*) c FROM revisions").fetchone()["c"], conn.execute("SELECT head_revision_id h FROM branches WHERE id=?", (ba,)).fetchone()["h"])
    monkeypatch.setenv("MERGE_FAILPOINT", "after_revision")
    with pytest.raises(RuntimeError):
        env.client.post(f"/api/reviews/{rid}/merge", headers=users["arjun"].h)
    after = (conn.execute("SELECT COUNT(*) c FROM revisions").fetchone()["c"], conn.execute("SELECT head_revision_id h FROM branches WHERE id=?", (ba,)).fetchone()["h"])
    assert before == after
    assert conn.execute("SELECT COUNT(*) c FROM merges").fetchone()["c"] == 0
    assert conn.execute("SELECT state FROM review_requests WHERE id=?", (rid,)).fetchone()["state"] == "Approved"
    monkeypatch.delenv("MERGE_FAILPOINT")
    assert users["arjun"].post(f"/api/reviews/{rid}/merge").status_code == 200       # retry succeeds once


def test_process_crash_mid_merge_leaves_intact_state_then_merge_works(env, users, conn):
    """Real process death: a subprocess runs the merge and os._exit()s INSIDE the transaction."""
    main, ba, bn = setup_branches(env, users)
    rid = make_review(env, users, ba, bn)
    pv = resolve_all(env, users, rid)
    users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]})
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    code = ("import sys; sys.path.insert(0, %r)\nfrom app import db, reviews\nc = db.connect()\nreviews.merge(c, 'A-EDITOR-1', %r)\n"
            % (str(__import__('pathlib').Path(__file__).resolve().parents[1]), rid))
    env_vars = {**os.environ, "APP_DATA_DIR": str(env.tmp), "MERGE_FAILPOINT": "crash_after_revision"}
    p = subprocess.run([sys.executable, "-X", "utf8", "-c", code], env=env_vars, capture_output=True, timeout=60)
    assert p.returncode == 3
    c2 = db.connect()                                                   # "restart": open the DB again
    assert c2.execute("SELECT COUNT(*) c FROM merges").fetchone()["c"] == 0
    assert c2.execute("SELECT COUNT(*) c FROM revisions WHERE kind='merge'").fetchone()["c"] == 0
    assert c2.execute("SELECT state FROM review_requests WHERE id=?", (rid,)).fetchone()["state"] == "Approved"
    assert c2.execute("SELECT head_revision_id h FROM branches WHERE id=?", (ba,)).fetchone()["h"] == pv["ours_rev"]
    assert c2.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    c2.close()
    m = users["arjun"].post(f"/api/reviews/{rid}/merge")
    assert m.status_code == 200 and m.json()["base_rev"] == pv["base_rev"]


def test_compare_two_revisions_shows_word_changes_added_removed_and_is_case_scoped(env, users):
    did, main, _ = env.ids["agreement_doc"]
    b = block(users["arjun"], main, "The Seller")
    hist0 = users["arjun"].get(f"/api/branches/{main}/history").json()
    r_old = hist0[0]["id"]
    users["arjun"].post(f"/api/branches/{main}/ops", {"op": new_op(
        changes=[{"block_id": b["id"], "base": b["markup"], "new": b["markup"].replace("3,000,000", "4,000,000")}],
        inserts=[{"block": {"id": "b_newpara01", "type": "paragraph", "level": 0, "markup": "A brand new clause."}, "after_id": b["id"]}])})
    r_new = users["arjun"].get(f"/api/branches/{main}/history").json()[0]["id"]
    assert r_new != r_old
    res = users["maya"].get(f"/api/revisions/{r_old}/compare/{r_new}")
    assert res.status_code == 200
    d = res.json()
    kinds = {c["block_id"]: c for c in d["changes"]}
    assert kinds[b["id"]]["status"] == "changed"
    assert any(x["op"] == "delete" and "3,000,000" in x["text"] for x in kinds[b["id"]]["diff"])
    assert any(x["op"] == "insert" and "4,000,000" in x["text"] for x in kinds[b["id"]]["diff"])
    assert kinds["b_newpara01"]["status"] == "added" and d["unchanged"] >= 1
    rev = users["maya"].get(f"/api/revisions/{r_new}/compare/{r_old}").json()
    assert {c["block_id"]: c["status"] for c in rev["changes"]}["b_newpara01"] == "removed"
    # other firm's partner: uniform not-found; and two different documents cannot be compared
    assert users["leena"].get(f"/api/revisions/{r_old}/compare/{r_new}").status_code == 404
    other = env.ids["note_doc"][1]
    ro = users["arjun"].get(f"/api/branches/{other}/history").json()[0]["id"]
    assert users["arjun"].get(f"/api/revisions/{r_old}/compare/{ro}").status_code == 400


def test_open_comments_on_a_conflicting_clause_are_shown_and_recorded_with_the_resolution(env, users, conn):
    main, ba, bn = setup_branches(env, users)
    rid = make_review(env, users, ba, bn)
    c = block(users["nisha"], bn, "The Seller")
    cid = users["kabir"].post(f"/api/branches/{bn}/comments", {"block_id": c["id"], "body": "Cap needs client sign-off", "start": 0, "end": 10}).json()["id"]
    done = users["kabir"].post(f"/api/branches/{bn}/comments", {"block_id": c["id"], "body": "typo already fixed", "start": 0, "end": 3}).json()["id"]
    assert users["kabir"].post(f"/api/comments/{done}/resolved").status_code == 200
    pv = resolve_all(env, users, rid)
    conf = next(x for x in pv["conflicts"] if x["block_id"] == c["id"])
    assert [o["id"] for o in conf["open_comments"]] == [cid]                       # resolved comment is not listed
    assert conf["open_comments"][0]["body"] == "Cap needs client sign-off" and conf["open_comments"][0]["author"]
    assert pv["resolutions"][c["id"]]["open_comments"] == [cid]                    # recorded with the chosen wording + reason
    assert users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 200
    assert users["arjun"].post(f"/api/reviews/{rid}/merge").status_code == 200
    row = conn.execute("SELECT detail FROM audit_log WHERE action='review.merge'").fetchone()
    detail = json.loads(row["detail"])
    assert any(cid in x["open_comments"] for x in detail["resolved_conflicts"])
    assert "Cap needs client sign-off" not in row["detail"]                         # ids only in the audit trail


def test_cannot_approve_a_draft_and_reapproval_after_changes_requested_is_clean(env, users):
    main, ba, bn = setup_branches(env, users)
    rid = users["arjun"].post("/api/reviews", {"source_branch_id": bn, "target_branch_id": ba, "title": "Draft only"}).json()["id"]
    pv = resolve_all(env, users, rid)                                             # preview exists while still Draft
    r = users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]})
    assert r.status_code == 409 and "submit" in r.json()["detail"].lower()
    assert users["maya"].get(f"/api/reviews/{rid}").json()["state"] == "Draft"
    users["arjun"].post(f"/api/reviews/{rid}/submit")
    assert users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 200
    # a reviewer asks for changes: approval is superseded and the old preview is retired
    assert users["kabir"].post(f"/api/reviews/{rid}/comments", {"body": "Please soften the cap", "kind": "changes"}).status_code == 200
    d = users["maya"].get(f"/api/reviews/{rid}").json()
    assert d["state"] == "Changes Requested" and d["approvals"][0]["status"] == "superseded"
    assert users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 409   # not approvable while changes are requested
    users["arjun"].post(f"/api/reviews/{rid}/submit")
    again = users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]})
    assert again.status_code == 409                                                # old preview is retired: needs a fresh one
    pv2 = resolve_all(env, users, rid)
    ok = users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv2["id"]})
    assert ok.status_code == 200
    d = users["maya"].get(f"/api/reviews/{rid}").json()
    assert d["state"] == "Approved" and [a["status"] for a in d["approvals"]].count("valid") == 1
    assert users["arjun"].post(f"/api/reviews/{rid}/merge").status_code == 200
