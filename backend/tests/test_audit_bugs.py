"""Bugs found by audits. Written before the fixes."""
import json

import pytest
from fastapi.testclient import TestClient

from app.main import app
from conftest import A
from helpers import block, edit, head, mkbranch, new_op
from test_task3_realtime import Sock

SELLER = "The Seller"


def main_branch(env):
    return env.ids["agreement_doc"][1]


def new_review(env, users, name="side", title="Cap change"):
    a = users["arjun"]
    source = mkbranch(a, env, name)
    b = block(a, source, SELLER)
    edit(a, source, b["id"], b["markup"].replace("3,000,000", "4,000,000"))
    r = a.post("/api/reviews", {"source_branch_id": source, "target_branch_id": main_branch(env), "title": title})
    assert r.status_code == 200, r.text
    return r.json()["id"], source


def preview_and_approve(users, rid):
    pv = users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": {}})
    assert pv.status_code == 200, pv.text
    r = users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv.json()["id"]})
    assert r.status_code == 200, r.text
    return pv.json()["id"], r.json()["approval_id"]


def approved_review(env, users):
    rid, source = new_review(env, users)
    assert users["arjun"].post(f"/api/reviews/{rid}/submit").status_code == 200
    preview_id, approval_id = preview_and_approve(users, rid)
    return rid, source, approval_id


def detail(u, rid):
    return u.get(f"/api/reviews/{rid}").json()


# ---------------------------------------------------------------- 1. a refused merge must keep what it decided
def stale_because_draft_changed(env, users, conn, rid, source, approval_id):
    """A real edit, then put the approval back as it was, as if the edit had not withdrawn it in time."""
    b = block(users["arjun"], source, SELLER)
    edit(users["arjun"], source, b["id"], b["markup"].replace("4,000,000", "4,500,000"))
    conn.execute("UPDATE approvals SET status='valid', reason=NULL WHERE id=?", (approval_id,))
    conn.execute("UPDATE review_requests SET state='Approved' WHERE id=?", (rid,))


def stale_because_text_differs(env, users, conn, rid, source, approval_id):
    conn.execute("UPDATE approvals SET merged_hash=? WHERE id=?", ("0" * 64, approval_id))


@pytest.mark.parametrize("make_stale", [stale_because_draft_changed, stale_because_text_differs])
def test_refused_stale_merge_supersedes_the_approval(env, users, conn, make_stale):
    rid, source, approval_id = approved_review(env, users)
    make_stale(env, users, conn, rid, source, approval_id)
    assert detail(users["maya"], rid)["state"] == "Approved"                 # the stale state is in place
    before = head(users["maya"], main_branch(env))["revision_id"]

    r = users["arjun"].post(f"/api/reviews/{rid}/merge")
    assert r.status_code == 409, r.text

    assert head(users["maya"], main_branch(env))["revision_id"] == before     # nothing was merged
    d = detail(users["maya"], rid)
    assert [(a["id"], a["status"]) for a in d["approvals"]] == [(approval_id, "superseded")]
    assert d["state"] == "In Review"
    assert d["merge"] is None
    assert conn.execute("SELECT COUNT(*) c FROM audit_log WHERE action='review.merge_refused' AND target_id=?", (rid,)).fetchone()["c"] == 1

    preview_and_approve(users, rid)                                           # and the normal way on still works
    assert users["arjun"].post(f"/api/reviews/{rid}/merge").status_code == 200


# ---------------------------------------------------------------- 2. presence after removal
@pytest.fixture
def rt(env):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def sock(rt):
    """Always closes the sockets, so a failing test cannot hang the run."""
    opened = []

    def make(user, branch):
        opened.append(Sock(rt, user, branch))
        return opened[-1]

    yield make
    for s in opened:
        try:
            s.close()
        except Exception:
            pass


def until_pong(s, marker):
    """Everything received up to the answer to a ping sent now. Never blocks: the pong always comes."""
    s.ws.send_text(json.dumps({"type": "ping", "t": marker}))
    got = []
    for _ in range(50):
        m = s.recv()
        if m["type"] == "pong" and m["t"] == marker:
            return got
        got.append(m)
    raise AssertionError("no pong")


def test_removed_person_who_sends_an_edit_leaves_the_presence_list(env, users, conn, sock):
    bid = main_branch(env)
    watcher = sock(users["arjun"], bid)
    leaver = sock(users["nisha"], bid)
    b = block(users["nisha"], bid, SELLER)
    leaver.ws.send_text(json.dumps({"type": "focus", "branch_id": bid, "block_id": b["id"]}))
    until_pong(leaver, 1)                                    # the server has handled the focus
    seen = [m for m in until_pong(watcher, 2) if m["type"] == "presence"]
    assert "Nisha Verma" in seen[-1]["users"] and seen[-1]["places"], seen

    # removed straight in the database: no REST call, so nothing else has told the live connections yet
    conn.execute("UPDATE memberships SET revoked_at=1 WHERE user_id=? AND case_id=?", (users["nisha"].id, A))
    leaver.send_op(new_op(changes=[{"block_id": b["id"], "base": b["markup"], "new": b["markup"] + " Late words."}]))
    got = until_pong(leaver, 3)
    assert any(m["type"] == "access_revoked" for m in got), got

    presence = [m for m in until_pong(watcher, 4) if m["type"] == "presence" and m["branch_id"] == bid]
    assert presence, "the others were never told that the removed person has gone"
    assert presence[-1]["users"] == ["Arjun Rao"]
    assert presence[-1]["places"] == []
    assert "Late words." not in users["arjun"].get(f"/api/branches/{bid}").text


# ---------------------------------------------------------------- 3. what an outside reviewer sees in activity
def make_firm_events(env, users):
    """At least one event of each kind that is the firm's own business."""
    m, bid = users["maya"], main_branch(env)
    ok = lambda r: (r.status_code == 200) or pytest.fail(r.text)
    ok(m.post(f"/api/cases/{A}/invitations", {"email": "leena@iyermenon.example", "role": "invited_reviewer"}))
    ok(m.patch(f"/api/cases/{A}/members/{users['nisha'].id}", {"role": "editor"}))
    ok(m.post(f"/api/cases/{A}/context", {"text": "Firm instruction", "source": "call note"}))
    b = block(m, bid, SELLER)
    ok(m.post(f"/api/branches/{bid}/ai", {"block_id": b["id"], "start": 0, "end": 10, "instruction": "Shorten"}))
    rid, _ = new_review(env, users)                    # create is an ordinary event the reviewer may see
    assert m.post(f"/api/reviews/{rid}/merge").status_code == 409          # refused: still a Draft
    ok(users["kabir"].post(f"/api/branches/{bid}/comments", {"block_id": b["id"], "body": "from outside"}))


def actions(u):
    r = u.get(f"/api/cases/{A}")
    assert r.status_code == 200, r.text
    return [a["action"] for a in r.json()["activity"]]


@pytest.mark.parametrize("prefix", ["invite.", "member.", "context.", "ai.", "task.", "review.merge_refused"])
def test_invited_reviewer_activity_leaves_out_firm_events(env, users, prefix):
    make_firm_events(env, users)
    for who in ("maya", "arjun"):
        assert any(x.startswith(prefix) for x in actions(users[who])), f"{who} should still see {prefix}"
    leaked = [x for x in actions(users["kabir"]) if x.startswith(prefix)]
    assert not leaked, leaked


def test_invited_reviewer_still_sees_ordinary_activity(env, users):
    make_firm_events(env, users)
    seen = actions(users["kabir"])
    assert "comment.add" in seen and "review.create" in seen, seen


# ---------------------------------------------------------------- 4. first preview, never approved (API side)
def test_first_preview_of_a_never_approved_review_reports_nothing_withdrawn(env, users):
    """The wrong message itself is in the screen (see frontend/tests/approval.test.cjs); this guards its data."""
    rid, _ = new_review(env, users)
    assert users["arjun"].post(f"/api/reviews/{rid}/submit").status_code == 200
    assert users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": {}}).status_code == 200
    d = detail(users["arjun"], rid)
    assert d["approvals"] == [] and d["preview_withdrawn"] is False


# ---------------------------------------------------------------- needed by "Send for approval"
def test_case_review_list_names_both_drafts(env, users):
    """sendForApproval() is given the case's reviews and must recognise one for the same two drafts."""
    rid, source = new_review(env, users)
    [r] = [x for x in users["arjun"].get(f"/api/cases/{A}").json()["reviews"] if x["id"] == rid]
    assert r["state"] == "Draft"
    assert r.get("source_branch_id") == source
    assert r.get("target_branch_id") == main_branch(env)
