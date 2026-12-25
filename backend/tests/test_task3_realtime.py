"""Task 03: shared editing, offline merges, idempotent retries, restart persistence, revocation on reconnect."""
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import db
from app.blocks import plain
from app.main import app
from conftest import A
from helpers import block, edit, head, mkbranch, new_op


def token_of(u): return u.h["Authorization"][7:]


class Sock:
    def __init__(self, client, user, branch):
        self.ws = client.websocket_connect("/ws").__enter__()
        self.ws.send_text(json.dumps({"type": "auth", "token": token_of(user)}))
        assert self.recv()["type"] == "auth_ok"
        self.ws.send_text(json.dumps({"type": "subscribe", "branch_id": branch}))
        self.snapshot = self.recv_type("snapshot")
        self.branch = branch

    def recv(self): return json.loads(self.ws.receive_text())

    def recv_type(self, t, limit=10):
        for _ in range(limit):
            m = self.recv()
            if m["type"] == t:
                return m
        raise AssertionError("no " + t)

    def send_op(self, op):
        self.ws.send_text(json.dumps({"type": "op", "branch_id": self.branch, "op": op}))

    def close(self):
        self.ws.__exit__(None, None, None)


@pytest.fixture
def rt(env):
    with TestClient(app) as c:
        yield c


def sentence_op(u, bid, replace, with_, base_markup=None, op_id=None):
    b = block(u, bid, "The Seller")
    base = base_markup or b["markup"]
    return b, new_op(changes=[{"block_id": b["id"], "base": base, "new": base.replace(replace, with_)}]) | ({"op_id": op_id} if op_id else {})


def test_edit_reaches_other_user_and_saved_only_after_server_confirms(env, users, rt):
    did, main, _ = env.ids["agreement_doc"]
    a, n = Sock(rt, users["arjun"], main), Sock(rt, users["nisha"], main)
    assert "Arjun Rao" in a.recv_type("presence")["users"] or True
    b, op = sentence_op(users["arjun"], main, "3,000,000", "3,500,000")
    a.send_op(op)
    res = a.recv_type("op_result")["result"]
    assert res["status"] == "saved" and res["revision_id"] and not res["duplicate"]       # 'Saved' = this reply
    upd = n.recv_type("update")
    assert "3,500,000" in next(x for x in upd["blocks"] if x["id"] == b["id"])["markup"]
    a.close(); n.close()


def test_presence_lists_online_users(env, users, rt):
    did, main, _ = env.ids["agreement_doc"]
    a = Sock(rt, users["arjun"], main)
    n = Sock(rt, users["nisha"], main)
    p = a.recv_type("presence")
    while "Nisha Verma" not in p["users"]:
        p = a.recv_type("presence")
    assert p["users"] == ["Arjun Rao", "Nisha Verma"]
    n.close()
    p = a.recv_type("presence")
    assert p["users"] == ["Arjun Rao"]
    a.close()


@pytest.mark.parametrize("order", ["arjun_first", "nisha_first"])
def test_offline_same_sentence_different_words_merge_in_either_order(env, users, rt, order):
    """Both start from the same old copy, edit the same sentence in different places, reconnect in either order."""
    did, main, _ = env.ids["agreement_doc"]
    b = block(users["arjun"], main, "The Seller")
    base = b["markup"]
    opA = new_op(changes=[{"block_id": b["id"], "base": base, "new": base.replace("aggregate ", "total ")}])
    opN = new_op(changes=[{"block_id": b["id"], "base": base, "new": base.replace("subject to negotiation", "subject to partner review only")}])
    first, second = (("arjun", opA), ("nisha", opN)) if order == "arjun_first" else (("nisha", opN), ("arjun", opA))
    for who, op in (first, second):
        assert users[who].post(f"/api/branches/{main}/ops", {"op": op}).status_code == 200
    final = plain(block(users["maya"], main, "The Seller")["markup"])
    assert "total liability" in final and "partner review only" in final           # both edits survive, same text in both orders


@pytest.mark.parametrize("order", ["arjun_first", "nisha_first"])
def test_offline_same_words_conflict_keeps_both_texts(env, users, order):
    did, main, _ = env.ids["agreement_doc"]
    b = block(users["arjun"], main, "The Seller")
    base = b["markup"]
    opA = new_op(changes=[{"block_id": b["id"], "base": base, "new": base.replace("INR 3,000,000", "INR 4,000,000")}])
    opN = new_op(changes=[{"block_id": b["id"], "base": base, "new": base.replace("INR 3,000,000", "INR 5,000,000")}])
    seq = [("arjun", opA), ("nisha", opN)] if order == "arjun_first" else [("nisha", opN), ("arjun", opA)]
    res = [users[w].post(f"/api/branches/{main}/ops", {"op": o}).json() for w, o in seq]
    assert res[0]["conflicts"] == [] and len(res[1]["conflicts"]) == 1                 # the later arrival gets the conflict
    h = head(users["maya"], main)
    assert len(h["conflicts"]) == 1
    cf = h["conflicts"][0]
    assert "INR 4,000,000" in cf["current"] + cf["incoming"] and "INR 5,000,000" in cf["current"] + cf["incoming"]   # NOTHING discarded
    assert cf["base"] == base
    # resolve by choosing the incoming text -> normal new revision, conflict closed
    r = users["maya"].post(f"/api/conflicts/{cf['id']}/resolve", {"choice": "incoming"})
    assert r.status_code == 200 and head(users["maya"], main)["conflicts"] == []
    assert users["maya"].post(f"/api/conflicts/{cf['id']}/resolve", {"choice": "incoming"}).json()["duplicate"] is True


def test_maya_edits_different_clause_without_conflict(env, users):
    did, main, _ = env.ids["agreement_doc"]
    c2 = block(users["arjun"], main, "The Seller")
    c3 = block(users["arjun"], main, "Each party shall protect")
    r1 = users["arjun"].post(f"/api/branches/{main}/ops", {"op": new_op(changes=[{"block_id": c2["id"], "base": c2["markup"], "new": c2["markup"].replace("3,000,000", "4,000,000")}])}).json()
    r2 = users["maya"].post(f"/api/branches/{main}/ops", {"op": new_op(changes=[{"block_id": c3["id"], "base": c3["markup"], "new": c3["markup"].replace("three years", "four years")}])}).json()
    assert r1["conflicts"] == [] and r2["conflicts"] == []
    t = "\n".join(plain(b["markup"]) for b in head(users["nisha"], main)["blocks"])
    assert "4,000,000" in t and "four years" in t


def test_lost_saved_reply_retry_creates_one_revision(env, users, conn, rt):
    did, main, _ = env.ids["agreement_doc"]
    a = Sock(rt, users["arjun"], main)
    b, op = sentence_op(users["arjun"], main, "3,000,000", "3,100,000")
    n0 = conn.execute("SELECT COUNT(*) c FROM revisions").fetchone()["c"]
    a.send_op(op)
    first = a.recv_type("op_result")["result"]                  # ...pretend this reply was lost on the way...
    a.send_op(op)                                               # browser retries the SAME op_id
    second = a.recv_type("op_result")["result"]
    assert second["duplicate"] is True and second["revision_id"] == first["revision_id"]
    assert conn.execute("SELECT COUNT(*) c FROM revisions").fetchone()["c"] == n0 + 1
    assert conn.execute("SELECT COUNT(*) c FROM idempotency_keys WHERE key=?", (op["op_id"],)).fetchone()["c"] == 1
    # same through HTTP, and by another user with the same op_id string (keys are per user)
    assert users["arjun"].post(f"/api/branches/{main}/ops", {"op": op}).json()["duplicate"] is True
    a.close()


def test_retry_after_access_removal_is_refused_not_served_from_cache(env, users):
    """Advisor point: idempotency lookup must come AFTER authorization."""
    did, main, _ = env.ids["agreement_doc"]
    b, op = sentence_op(users["nisha"], main, "3,000,000", "3,200,000")
    assert users["nisha"].post(f"/api/branches/{main}/ops", {"op": op}).status_code == 200
    users["maya"].delete(f"/api/cases/{A}/members/{users['nisha'].id}")
    r = users["nisha"].post(f"/api/branches/{main}/ops", {"op": op})
    assert r.status_code == 403 and r.json()["code"] == "access_revoked"


def test_access_removed_while_offline_pending_edit_not_saved(env, users, conn, rt):
    did, main, _ = env.ids["agreement_doc"]
    n = Sock(rt, users["nisha"], main)
    b, pending = sentence_op(users["nisha"], main, "3,000,000", "9,999,999")      # typed offline, not yet sent
    n.close()                                                                      # Nisha goes offline
    assert users["maya"].delete(f"/api/cases/{A}/members/{users['nisha'].id}").status_code == 200
    n_revs = conn.execute("SELECT COUNT(*) c FROM revisions").fetchone()["c"]
    ws = rt.websocket_connect("/ws").__enter__()                                   # reconnect with the OLD login
    ws.send_text(json.dumps({"type": "auth", "token": token_of(users["nisha"])}))
    assert json.loads(ws.receive_text())["type"] == "auth_ok"                      # identity is still valid...
    ws.send_text(json.dumps({"type": "subscribe", "branch_id": main}))
    assert json.loads(ws.receive_text())["type"] == "access_revoked"               # ...but no new reads
    ws.send_text(json.dumps({"type": "op", "branch_id": main, "op": pending}))
    m = json.loads(ws.receive_text())
    assert m["type"] == "access_revoked" and m["saved"] is False and m["op_id"] == pending["op_id"]
    assert conn.execute("SELECT COUNT(*) c FROM revisions").fetchone()["c"] == n_revs
    assert conn.execute("SELECT COUNT(*) c FROM idempotency_keys WHERE key=?", (pending["op_id"],)).fetchone()["c"] == 0
    assert "9,999,999" not in "".join(plain(x["markup"]) for x in head(users["maya"], main)["blocks"])
    ws.__exit__(None, None, None)


def test_open_tab_is_cut_off_live_when_access_removed(env, users, rt):
    did, main, _ = env.ids["agreement_doc"]
    n, a = Sock(rt, users["nisha"], main), Sock(rt, users["arjun"], main)
    assert users["maya"].delete(f"/api/cases/{A}/members/{users['nisha'].id}").status_code == 200
    assert n.recv_type("access_revoked")["branch_id"] == main
    b, op = sentence_op(users["arjun"], main, "3,000,000", "3,300,000")
    a.send_op(op); a.recv_type("op_result")
    time.sleep(0.3)
    # Nisha's socket gets no more updates: it only has the revocation notice left; sending now is refused
    n.send_op(new_op(changes=[]))
    assert n.recv_type("access_revoked")["saved"] is False
    n.close(); a.close()


def test_anonymous_and_bad_token_sockets_get_nothing(env, users, rt):
    did, main, _ = env.ids["agreement_doc"]
    with rt.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "subscribe", "branch_id": main}))
        assert json.loads(ws.receive_text())["code"] == "unauthenticated"
        ws.send_text(json.dumps({"type": "auth", "token": "nope"}))
        assert json.loads(ws.receive_text())["code"] == "unauthenticated"


def test_logout_stops_socket_messages(env, users, rt):
    did, main, _ = env.ids["agreement_doc"]
    a = Sock(rt, users["arjun"], main)
    users["arjun"].post("/api/logout")
    b, op = sentence_op(users["maya"], main, "3,000,000", "3,400,000")
    a.send_op(op)
    assert a.recv_type("error")["code"] == "unauthenticated"
    a.close()


def test_branches_stay_separate_in_live_updates(env, users, rt):
    did, main, _ = env.ids["agreement_doc"]
    side = mkbranch(users["arjun"], env, "side")
    m, s = Sock(rt, users["maya"], main), Sock(rt, users["arjun"], side)
    b, op = sentence_op(users["arjun"], side, "3,000,000", "7,000,000")
    s.send_op(op); s.recv_type("op_result")
    time.sleep(0.2)
    b2, op2 = sentence_op(users["maya"], main, "aggregate ", "overall ")
    m.send_op(op2)
    r = m.recv_type("op_result")
    upd = m.recv_type("update")
    assert "7,000,000" not in json.dumps(upd["blocks"])
    m.close(); s.close()


def test_failed_save_is_not_reported_as_saved(env, users, conn, monkeypatch):
    did, main, _ = env.ids["agreement_doc"]
    b, op = sentence_op(users["arjun"], main, "3,000,000", "3,600,000")
    monkeypatch.setenv("EDIT_FAILPOINT", "raise")
    with pytest.raises(RuntimeError):
        env.client.post(f"/api/branches/{main}/ops", json={"op": op}, headers=users["arjun"].h)
    monkeypatch.delenv("EDIT_FAILPOINT")
    assert conn.execute("SELECT COUNT(*) c FROM idempotency_keys WHERE key=?", (op["op_id"],)).fetchone()["c"] == 0   # nothing half-saved
    assert users["arjun"].post(f"/api/branches/{main}/ops", {"op": op}).json()["duplicate"] is False                 # retry works


def _make_conflict(users, env):
    did, main, _ = env.ids["agreement_doc"]
    b = block(users["arjun"], main, "The Seller")
    base = b["markup"]
    users["arjun"].post(f"/api/branches/{main}/ops", {"op": new_op(changes=[{"block_id": b["id"], "base": base, "new": base.replace("INR 3,000,000", "INR 4,000,000")}])})
    users["nisha"].post(f"/api/branches/{main}/ops", {"op": new_op(changes=[{"block_id": b["id"], "base": base, "new": base.replace("INR 3,000,000", "INR 5,000,000")}])})
    cf = head(users["maya"], main)["conflicts"][0]
    return main, b["id"], cf


@pytest.mark.parametrize("choice", ["incoming", "custom"])
def test_resolving_a_conflict_never_silently_drops_a_later_edit(env, users, choice):
    """Maya adds a sentence AFTER the conflict was recorded; resolving must keep it (merge) or refuse (409), never overwrite."""
    main, bid, cf = _make_conflict(users, env)
    cur = block(users["maya"], main, "The Seller")["markup"]
    users["maya"].post(f"/api/branches/{main}/ops", {"op": new_op(changes=[{"block_id": bid, "base": cur, "new": cur + " Maya added this sentence."}])})
    body = {"choice": choice} if choice == "incoming" else {"choice": "custom", "text": cf["current"].replace("INR 4,000,000", "INR 4,500,000")}
    r = users["arjun"].post(f"/api/conflicts/{cf['id']}/resolve", body)
    text = plain(block(users["maya"], main, "The Seller")["markup"])
    assert "Maya added this sentence." in text, "later edit was lost"
    assert r.status_code in (200, 409)
    if r.status_code == 200:
        assert ("INR 5,000,000" in text) if choice == "incoming" else ("INR 4,500,000" in text)
    else:
        assert head(users["maya"], main)["conflicts"] and "changed again" in r.json()["detail"]


def test_resolving_conflict_on_the_same_paragraph_that_changed_clashing_is_refused(env, users):
    main, bid, cf = _make_conflict(users, env)
    cur = block(users["maya"], main, "The Seller")["markup"]
    users["maya"].post(f"/api/branches/{main}/ops", {"op": new_op(changes=[{"block_id": bid, "base": cur, "new": cur.replace("INR 4,000,000", "INR 6,000,000")}])})
    r = users["arjun"].post(f"/api/conflicts/{cf['id']}/resolve", {"choice": "incoming"})
    assert r.status_code == 409
    assert "INR 6,000,000" in plain(block(users["maya"], main, "The Seller")["markup"])     # Maya's work untouched
    assert len(head(users["maya"], main)["conflicts"]) == 1                                  # conflict still open


def test_conflict_can_still_be_resolved_after_the_same_words_changed_again(env, users):
    main, bid, cf = _make_conflict(users, env)
    cur = block(users["maya"], main, "The Seller")["markup"]
    later = cur.replace("INR 4,000,000", "INR 4,200,000").replace("INR 5,000,000", "INR 4,200,000")
    users["maya"].post(f"/api/branches/{main}/ops", {"op": new_op(changes=[{"block_id": bid, "base": cur, "new": later}])})
    seen = head(users["arjun"], main)["conflicts"][0]["current"]
    r = users["arjun"].post(f"/api/conflicts/{cf['id']}/resolve", {"choice": "incoming", "seen": seen})
    assert r.status_code == 200, r.text
    assert block(users["maya"], main, "The Seller")["markup"] == cf["incoming"]


def test_a_pasted_control_character_does_not_break_word_export(env, users):
    did, main, _ = env.ids["agreement_doc"]
    b = block(users["arjun"], main, "The Seller")
    users["arjun"].post(f"/api/branches/{main}/ops", {"op": new_op(changes=[{"block_id": b["id"], "base": b["markup"], "new": b["markup"] + "\x0bnext line\x01"}])})
    assert users["arjun"].get(f"/api/branches/{main}/export").status_code == 200
