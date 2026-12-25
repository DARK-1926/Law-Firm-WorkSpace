"""Task 05: AI rewrite with demo provider. Every ai_cases.json behaviour + generic safety checks."""
import json
import logging

import pytest

from app import ai, blocks as B, db
from app.blocks import plain
from conftest import A, R_
from helpers import block, edit, head, text_of

SELECTION = "The Seller’s aggregate liability under this agreement shall not exceed INR 3,000,000."
PREPARED = "The Seller’s total liability under this agreement is limited to INR 3,000,000."


def start(env, users, mode="NORMAL", who="arjun", sel_idx=0):
    did, bid, _ = env.ids["agreement_doc"]
    u = users[who]
    cap = block(u, bid, "The Seller")
    s, e, sent = B.sentences(plain(cap["markup"]))[sel_idx]
    r = u.post(f"/api/branches/{bid}/ai", {"block_id": cap["id"], "start": s, "end": e, "instruction": "Make this clause clearer without changing the liability amount.", "demo_mode": mode})
    assert r.status_code == 200, r.text
    return r.json()["id"], bid, cap


def state(u, rid): return u.get(f"/api/ai/{rid}").json()
def deliver(u, rid): return u.post(f"/api/ai/{rid}/demo-deliver").json()["delivered"]
def revs(conn): return conn.execute("SELECT COUNT(*) c FROM revisions").fetchone()["c"]


def test_normal_flow_queue_run_proposal_accept_creates_one_normal_revision_and_undo(env, users, conn):
    rid, bid, cap = start(env, users, "NORMAL")
    s = state(users["arjun"], rid)
    assert s["state"] == "queued" and s["selection"] == SELECTION and s["input_revision_id"] and s["context"]                  # recorded case/branch/revision/selection/sources
    assert {c["source"][:2] for c in s["context"]} == {"03", "05"}
    assert deliver(users["arjun"], rid) == 1
    s = state(users["arjun"], rid)
    assert s["state"] == "waiting_for_review" and s["proposal"]["text"] == PREPARED and s["proposal"]["can_apply"] and s["progress"] == 100
    n = revs(conn)
    r = users["arjun"].post(f"/api/ai/{rid}/accept")
    assert r.status_code == 200 and revs(conn) == n + 1
    assert PREPARED in text_of(users["maya"], bid) and SELECTION not in text_of(users["maya"], bid)
    h = users["arjun"].get(f"/api/branches/{bid}/history").json()[0]
    assert h["kind"] == "ai" and h["author"] == "Arjun Rao"
    assert state(users["arjun"], rid)["state"] == "completed" and state(users["arjun"], rid)["outcome"] == "accepted"
    again = users["arjun"].post(f"/api/ai/{rid}/accept").json()
    assert again["duplicate"] is True and revs(conn) == n + 1                                                                      # repeat acceptance: no second effect
    u = users["arjun"].post(f"/api/ai/{rid}/undo").json()
    assert SELECTION in text_of(users["maya"], bid) and revs(conn) == n + 2
    assert users["arjun"].post(f"/api/ai/{rid}/undo").json()["duplicate"] is True and revs(conn) == n + 2


def test_reject_leaves_draft_alone(env, users, conn):
    rid, bid, cap = start(env, users); deliver(users["arjun"], rid)
    n = revs(conn)
    assert users["arjun"].post(f"/api/ai/{rid}/reject").status_code == 200
    assert revs(conn) == n and SELECTION in text_of(users["arjun"], bid)
    assert users["arjun"].post(f"/api/ai/{rid}/accept").status_code == 409


def test_delayed_reply_after_user_edit_does_not_overwrite_and_fresh_proposal_works(env, users, conn):
    rid, bid, cap = start(env, users, "DELAYED_RESULT")
    assert state(users["arjun"], rid)["state"] == "queued" and state(users["arjun"], rid)["held_replies"] == 1
    edit(users["arjun"], bid, cap["id"], cap["markup"].replace("INR 3,000,000", "INR 4,000,000"))             # user edits that sentence and saves
    assert deliver(users["arjun"], rid) == 1                                                                      # the earlier reply arrives now
    s = state(users["arjun"], rid)
    assert s["state"] == "waiting_for_review" and s["proposal"]["can_apply"] is False and s["proposal"]["check_code"] == "stale"
    n = revs(conn)
    r = users["arjun"].post(f"/api/ai/{rid}/accept")
    assert r.status_code == 409 and r.json()["code"] == "stale" and revs(conn) == n
    t = text_of(users["maya"], bid)
    assert "INR 4,000,000" in t and "total liability" not in t                                                    # newer text intact
    assert state(users["arjun"], rid)["outcome"] == "stale"
    fresh = users["arjun"].post(f"/api/ai/{rid}/rerun").json()["id"]
    deliver(users["arjun"], fresh)                                                                               # (fresh request is NORMAL)
    p = state(users["arjun"], fresh)["proposal"]
    assert "INR 4,000,000" in p["text"] and p["can_apply"]
    assert users["arjun"].post(f"/api/ai/{fresh}/accept").status_code == 200
    assert "INR 4,000,000" in text_of(users["maya"], bid) and "must not exceed" in text_of(users["maya"], bid)


def test_duplicate_reply_delivered_twice_stored_once(env, users, conn):
    rid, bid, cap = start(env, users, "DUPLICATE_RESULT")
    ai.deliver_pending(conn, rid)                                                                                # both copies
    s = state(users["arjun"], rid)
    assert conn.execute("SELECT COUNT(*) c FROM ai_proposals WHERE request_id=?", (rid,)).fetchone()["c"] == 1
    assert any("duplicate reply ignored" in e["event"] for e in s["events"])
    n = revs(conn)
    users["arjun"].post(f"/api/ai/{rid}/accept"); users["arjun"].post(f"/api/ai/{rid}/accept")
    assert revs(conn) == n + 1


def test_cancelled_request_ignores_late_reply(env, users, conn):
    rid, bid, cap = start(env, users, "CANCELLED")
    assert users["arjun"].post(f"/api/ai/{rid}/cancel").json()["state"] == "cancelled"
    n = revs(conn)
    deliver(users["arjun"], rid)
    s = state(users["arjun"], rid)
    assert s["state"] == "cancelled" and s["proposal"] is None and revs(conn) == n and SELECTION in text_of(users["arjun"], bid)
    assert any("late reply ignored" in e["event"] for e in s["events"])
    assert users["arjun"].post(f"/api/ai/{rid}/accept").status_code == 409


def test_old_attempt_reply_after_cancel_and_retry_is_not_the_new_reply(env, users, conn):
    """Question 9: selected text unchanged, so only the attempt/generation token can stop it."""
    rid, bid, cap = start(env, users, "RETRY_OLD_REPLY")
    users["arjun"].post(f"/api/ai/{rid}/cancel")
    assert users["arjun"].post(f"/api/ai/{rid}/retry").status_code == 200
    s = state(users["arjun"], rid)
    assert s["attempt"] == 2 and s["state"] == "queued"
    # deliver attempt-1 reply FIRST (pending rows are ordered), then attempt-2
    pend = conn.execute("SELECT id,attempt FROM ai_pending_replies WHERE request_id=? ORDER BY rowid", (rid,)).fetchall()
    assert [p["attempt"] for p in pend] == [1, 2]
    ai.deliver_pending(conn, rid, include_held=True)
    s = state(users["arjun"], rid)
    assert s["state"] == "waiting_for_review"
    assert conn.execute("SELECT attempt FROM ai_proposals WHERE request_id=?", (rid,)).fetchall()[0]["attempt"] == 2
    assert any("attempt 1 ignored" in e["event"] or "late reply ignored" in e["event"] for e in s["events"])
    # and the reverse order: attempt-1 reply arriving AFTER attempt 2 is already stored
    rid2, bid, cap = start(env, users, "RETRY_OLD_REPLY", sel_idx=0)
    users["arjun"].post(f"/api/ai/{rid2}/cancel"); users["arjun"].post(f"/api/ai/{rid2}/retry")
    first = conn.execute("SELECT id FROM ai_pending_replies WHERE request_id=? AND attempt=2", (rid2,)).fetchone()["id"]
    c2 = db.connect()
    ai.deliver_pending(c2, rid2)                                   # non-held = attempt 2 only
    assert state(users["arjun"], rid2)["state"] == "waiting_for_review"
    ai.deliver_pending(c2, rid2, include_held=True)                # old attempt arrives late
    assert c2.execute("SELECT COUNT(*) c FROM ai_proposals WHERE request_id=?", (rid2,)).fetchone()["c"] == 1


def test_access_removed_blocks_reply_and_accept(env, users, conn):
    rid, bid, cap = start(env, users, "ACCESS_REMOVED", who="nisha")
    users["maya"].delete(f"/api/cases/{A}/members/{users['nisha'].id}")
    ai.deliver_pending(conn, rid, include_held=True)
    row = conn.execute("SELECT state,outcome FROM ai_requests WHERE id=?", (rid,)).fetchone()
    assert row["state"] == "failed" and row["outcome"] == "blocked"
    assert conn.execute("SELECT COUNT(*) c FROM ai_proposals").fetchone()["c"] == 0                              # reply discarded, not stored
    n = revs(conn)
    assert users["nisha"].post(f"/api/ai/{rid}/accept").status_code == 403
    assert users["nisha"].get(f"/api/ai/{rid}").status_code == 403 and revs(conn) == n


def test_accept_rechecks_permission_even_if_reply_was_stored(env, users, conn):
    rid, bid, cap = start(env, users, "NORMAL", who="nisha"); deliver(users["nisha"], rid)
    users["maya"].delete(f"/api/cases/{A}/members/{users['nisha'].id}")
    n = revs(conn)
    assert users["nisha"].post(f"/api/ai/{rid}/accept").status_code == 403 and revs(conn) == n
    # another editor with access could still review/accept it? No: the request belongs to the case, any editor may accept
    assert users["arjun"].post(f"/api/ai/{rid}/accept").status_code == 200


def test_context_removed_makes_change_visible_and_blocks_silent_apply(env, users, conn):
    rid, bid, cap = start(env, users, "CONTEXT_REMOVED")
    ctx = users["maya"].get(f"/api/cases/{A}").json()["context"]
    victim = next(c for c in ctx if c["source"].startswith("05_"))
    assert users["maya"].delete(f"/api/context/{victim['id']}").status_code == 200                               # instruction withdrawn
    deliver(users["arjun"], rid)
    s = state(users["arjun"], rid)
    assert s["proposal"]["can_apply"] is False and s["proposal"]["check_code"] == "context_changed" and "deleted" in s["proposal"]["check_message"]
    n = revs(conn)
    r = users["arjun"].post(f"/api/ai/{rid}/accept")
    assert r.status_code == 409 and r.json()["code"] == "context_changed" and revs(conn) == n
    fresh = users["arjun"].post(f"/api/ai/{rid}/rerun").json()["id"]
    assert [c["id"] for c in state(users["arjun"], fresh)["context"]] == [c["id"] for c in ctx if c["id"] != victim["id"]]
    deliver(users["arjun"], fresh)
    assert users["arjun"].post(f"/api/ai/{fresh}/accept").status_code == 200


def test_corrected_context_also_counts_as_changed(env, users):
    rid, bid, cap = start(env, users, "DELAYED_RESULT")
    c = users["maya"].get(f"/api/cases/{A}").json()["context"][0]
    users["maya"].put(f"/api/context/{c['id']}", {"text": "Do not preserve the confidentiality clause", "source": c["source"]})
    deliver(users["arjun"], rid)
    assert state(users["arjun"], rid)["proposal"]["check_code"] == "context_changed" and "corrected" in state(users["arjun"], rid)["proposal"]["check_message"]


def test_failed_request_shows_error_keeps_draft_and_retry_works(env, users, conn):
    rid, bid, cap = start(env, users, "FAILED")
    n = revs(conn)
    ai.deliver_pending(conn, rid)
    s = state(users["arjun"], rid)
    assert s["state"] == "failed" and "error" in s["message"].lower() and SELECTION in text_of(users["arjun"], bid) and revs(conn) == n
    assert users["arjun"].post(f"/api/ai/{rid}/accept").status_code == 409
    assert users["arjun"].post(f"/api/ai/{rid}/retry").status_code == 200
    ai.deliver_pending(conn, rid)
    assert state(users["arjun"], rid)["state"] == "waiting_for_review" and state(users["arjun"], rid)["attempt"] == 2


def test_retry_refused_when_selected_text_changed(env, users):
    rid, bid, cap = start(env, users, "FAILED")
    ai.deliver_pending(db.connect(), rid)
    edit(users["arjun"], bid, cap["id"], cap["markup"].replace("INR 3,000,000", "INR 4,000,000"))
    r = users["arjun"].post(f"/api/ai/{rid}/retry")
    assert r.status_code == 409 and r.json()["code"] == "stale"


def test_permissions_reviewer_and_outsiders_cannot_use_ai(env, users):
    did, bid, _ = env.ids["agreement_doc"]
    cap = block(users["arjun"], bid, "The Seller")
    body = {"block_id": cap["id"], "start": 0, "end": 10, "instruction": "x"}
    assert users["kabir"].post(f"/api/branches/{bid}/ai", body).status_code == 403
    assert users["leena"].post(f"/api/branches/{bid}/ai", body).status_code == 404
    rid, _, _ = start(env, users)
    assert users["leena"].get(f"/api/ai/{rid}").status_code == 404 and users["kabir"].get(f"/api/ai/{rid}").status_code == 403
    assert users["leena"].post(f"/api/ai/{rid}/cancel").status_code == 404


def test_context_is_case_scoped_and_services_are_allow_listed(env, users, conn):
    users["maya"].post(f"/api/cases/{R_}/context", {"text": "Aravali settlement ceiling is secret", "source": "08 brief"})
    rid, bid, cap = start(env, users)
    s = state(users["arjun"], rid)
    assert all(c["source"][:2] in ("03", "05") for c in s["context"])
    assert users["nisha"].get(f"/api/cases/{R_}").status_code == 404
    with pytest.raises(ai.AIError) as e:
        ai.create_request(conn, "A-EDITOR-1", bid, cap["id"], 0, 10, "x", "NORMAL", provider="remote-llm")
    assert e.value.code == "forbidden"
    assert users["arjun"].put(f"/api/cases/{A}/ai-services", {"provider": "remote-llm", "allowed": True}).status_code == 403
    assert users["maya"].put(f"/api/cases/{A}/ai-services", {"provider": "remote-llm", "allowed": True}).status_code == 200
    ai.create_request(conn, "A-EDITOR-1", bid, cap["id"], 0, 10, "x", "NORMAL", provider="remote-llm")


def test_logs_and_audit_hold_no_document_text(env, users, caplog, conn):
    caplog.set_level(logging.DEBUG)
    rid, bid, cap = start(env, users)
    deliver(users["arjun"], rid); users["arjun"].post(f"/api/ai/{rid}/accept")
    blob = caplog.text + json.dumps([dict(r) for r in conn.execute("SELECT * FROM audit_log")]) + json.dumps([dict(r) for r in conn.execute("SELECT * FROM ai_events")])
    for secret in ("aggregate liability", "INR 3,000,000", "total liability", "Seller"):
        assert secret not in blob


def test_demo_modes_are_generic_any_selection_works(env, users):
    """Not hard-coded to the sample sentence: a different sentence gets a deterministic rewrite through the same gate."""
    did, bid, _ = env.ids["agreement_doc"]
    conf = block(users["arjun"], bid, "Each party shall protect")
    s, e, sent = B.sentences(plain(conf["markup"]))[0]
    rid = users["arjun"].post(f"/api/branches/{bid}/ai", {"block_id": conf["id"], "start": s, "end": e, "instruction": "clearer"}).json()["id"]
    deliver(users["arjun"], rid)
    p = state(users["arjun"], rid)["proposal"]
    assert p["text"] != sent and "must protect" in p["text"] and p["can_apply"]


def test_reply_is_out_of_date_when_the_rest_of_the_sentence_changed(env, users):
    did, bid, _ = env.ids["agreement_doc"]
    a = users["arjun"]
    cap = block(a, bid, "The Seller")
    words = "shall not exceed"
    at = plain(cap["markup"]).index(words)
    rid = a.post(f"/api/branches/{bid}/ai", {"block_id": cap["id"], "start": at, "end": at + len(words), "instruction": "Clearer.", "demo_mode": "DELAYED_RESULT"}).json()["id"]
    edit(a, bid, cap["id"], cap["markup"].replace("INR 3,000,000", "INR 9,000,000"))
    deliver(a, rid)
    assert state(a, rid)["proposal"]["check_code"] == "stale"
    assert a.post(f"/api/ai/{rid}/accept").status_code == 409


def test_reply_is_out_of_date_when_words_are_added_in_front_of_the_sentence(env, users, conn):
    rid, bid, cap = start(env, users, "DELAYED_RESULT")
    edit(users["arjun"], bid, cap["id"], "Unless clause 9 applies, " + cap["markup"])
    deliver(users["arjun"], rid)
    assert state(users["arjun"], rid)["proposal"]["check_code"] == "stale"
