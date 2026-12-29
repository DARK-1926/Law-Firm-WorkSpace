"""Regression tests for problems found while reviewing the prototype."""
import io
import json
import time
import zipfile

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import revisions as R
from app.main import app
from conftest import A
from helpers import block, head, mkbranch, new_op
from test_task2_editor import table, upload_v2
from test_task3_realtime import Sock


@pytest.fixture
def rt(env):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def sock(rt):
    """Opens live sockets and always closes them, so a failing test cannot hang the run."""
    opened = []
    def make(user, branch):
        opened.append(Sock(rt, user, branch))
        return opened[-1]
    yield make
    for x in opened:
        try:
            x.close()
        except Exception:
            pass


def op_url(bid):
    return f"/api/branches/{bid}/ops"


# ---------------------------------------------------------------- stuck save: the server names the bad paragraph
def test_rejected_edit_names_the_paragraph_and_other_paragraphs_still_save(env, users, sock):
    did, main, _ = env.ids["agreement_doc"]
    bad = block(users["arjun"], main, "The Seller")
    other = block(users["arjun"], main, "Each party shall protect")
    s = sock(users["arjun"], main)
    op = new_op(changes=[{"block_id": bad["id"], "base": bad["markup"], "new": "<b>broken"}])
    s.send_op(op)
    m = s.recv_type("op_rejected")
    assert m["code"] == "bad_op" and m["block_id"] == bad["id"] and m["saved"] is False
    s.send_op(new_op(changes=[{"block_id": other["id"], "base": other["markup"], "new": other["markup"] + " Extra words."}]))
    assert s.recv_type("op_result")["result"]["status"] == "saved"


# ---------------------------------------------------------------- review table
def test_30_days_against_not_agreed_needs_review(env, users):
    assert table(users["arjun"])["notice_period"]["status"].startswith("Unknown")     # before v2 nobody states a number
    upload_v2(env, users)
    row = table(users["arjun"])["notice_period"]
    assert "needs review" in row["status"] and "not agreed" in row["status"]


def test_stated_value_against_only_proposed_value_needs_review(env, users):
    upload_v2(env, users)
    row = table(users["arjun"])["effective_date"]
    assert "needs review" in row["status"] and "proposed" in row["status"]


# ---------------------------------------------------------------- logout and expiry close live updates
def _drain_after_ping(sock, marker):
    """Everything the socket still receives must not contain the marker."""
    seen = []
    try:
        sock.ws.send_text(json.dumps({"type": "ping", "t": 1}))
        for _ in range(10):
            m = sock.recv()
            seen.append(m)
            if m["type"] in ("pong", "error"):
                break
    except (WebSocketDisconnect, RuntimeError):
        pass
    assert marker not in json.dumps(seen), "document text reached a signed-out socket"
    return seen


def test_logout_closes_the_live_connection(env, users, sock):
    did, main, _ = env.ids["agreement_doc"]
    gone = sock(users["nisha"], main)
    stays = sock(users["arjun"], main)
    assert users["nisha"].post("/api/logout").status_code == 200
    b = block(users["maya"], main, "The Seller")
    users["maya"].post(op_url(main), {"op": new_op(changes=[{"block_id": b["id"], "base": b["markup"], "new": b["markup"] + " SECRETMARKER"}])})
    assert "SECRETMARKER" in json.dumps(stays.recv_type("update"))
    time.sleep(0.3)
    seen = _drain_after_ping(gone, "SECRETMARKER")
    assert not any(m["type"] == "pong" for m in seen), "signed-out socket still answered"


def test_expired_session_gets_no_pushed_text(env, users, sock):
    from app import clock
    from conftest import Who
    did, main, _ = env.ids["agreement_doc"]
    old = sock(users["nisha"], main)
    clock.advance(13 * 3600)
    maya = Who(env.client, "maya")
    b = block(maya, main, "The Seller")
    maya.post(op_url(main), {"op": new_op(changes=[{"block_id": b["id"], "base": b["markup"], "new": b["markup"] + " SECRETMARKER"}])})
    time.sleep(0.5)
    _drain_after_ping(old, "SECRETMARKER")
    clock.reset()


# ---------------------------------------------------------------- the server decides the revision kind and note
def test_client_cannot_choose_revision_kind_or_note(env, users):
    did, main, _ = env.ids["agreement_doc"]
    b = block(users["arjun"], main, "The Seller")
    r = users["arjun"].post(op_url(main), {"op": new_op(changes=[{"block_id": b["id"], "base": b["markup"], "new": b["markup"] + " x"}],
                                                        kind="merge", note="Merged review: fake")})
    assert r.status_code == 200
    top = users["arjun"].get(f"/api/branches/{main}/history").json()[0]
    assert top["kind"] == "edit" and "Merged" not in top["note"]
    assert top["author_id"]                       # history groups typing by person, not by name


# ---------------------------------------------------------------- merge base stays fast on long histories
def test_shared_start_is_found_quickly_after_hundreds_of_saves(env, users, conn):
    from app import db
    did, main, _ = env.ids["agreement_doc"]
    blocks = R.load_blocks(conn, conn.execute("SELECT head_revision_id h FROM branches WHERE id=?", (main,)).fetchone()["h"])
    def grow(branch, n):
        with db.tx(conn):
            for _ in range(n):
                head_id = conn.execute("SELECT head_revision_id h FROM branches WHERE id=?", (branch,)).fetchone()["h"]
                R.commit_revision(conn, did, branch, [head_id], "A-EDITOR-1", "grow", "edit", blocks)
    grow(main, 600)
    other = mkbranch(users["arjun"], env, "long-lived")
    fork = conn.execute("SELECT head_revision_id h FROM branches WHERE id=?", (main,)).fetchone()["h"]
    grow(main, 20); grow(other, 20)
    heads = [conn.execute("SELECT head_revision_id h FROM branches WHERE id=?", (x,)).fetchone()["h"] for x in (main, other)]
    t0 = time.perf_counter()
    base = R.best_common_ancestor(conn, *heads)
    took = time.perf_counter() - t0
    assert base == fork
    assert took < 1.0, f"took {took:.1f}s"


# ---------------------------------------------------------------- malformed requests are refused, not crashed
@pytest.mark.parametrize("extra", [
    {"changes": "abc"}, {"changes": [1]}, {"changes": [{"block_id": ["x"], "base": "a", "new": "b"}]},
    {"inserts": [{"block": "x"}]}, {"inserts": "x"}, {"inserts": [{"block": {"id": "b_qqqqqqqq", "type": ["p"], "markup": "t"}}]},
    {"moves": ["x"]}, {"moves": [{"block_id": {}}]}, {"deletes": [None]}, {"retypes": [5]}, {"retypes": {"a": 1}},
])
def test_malformed_ops_are_rejected_with_400(env, users, extra):
    did, main, _ = env.ids["agreement_doc"]
    assert users["arjun"].post(op_url(main), {"op": new_op(**extra)}).status_code == 400


# ---------------------------------------------------------------- role change reaches the open tab
def test_role_change_is_pushed_to_open_tabs(env, users, sock):
    did, main, _ = env.ids["agreement_doc"]
    s = sock(users["nisha"], main)
    uid = users["nisha"].id
    assert users["maya"].patch(f"/api/cases/{A}/members/{uid}", {"role": "invited_reviewer"}).status_code == 200
    time.sleep(0.5)
    s.ws.send_text(json.dumps({"type": "ping", "t": 1}))        # guarantees there is always something to read
    seen = []
    for _ in range(10):
        seen.append(s.recv())
        if seen[-1]["type"] == "pong":
            break
    m = next((x for x in seen if x["type"] == "role_changed"), None)
    assert m and m["role"] == "invited_reviewer" and m["branch_id"] == main, seen


# ---------------------------------------------------------------- damaged uploads, caching, comments across branches
@pytest.mark.parametrize("name,data", [("broken.pdf", b"%PDF-1.7\nnot really a pdf"), ("broken.docx", None)])
def test_damaged_file_is_refused_with_400_not_a_crash(env, users, name, data):
    if data is None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("[Content_Types].xml", "<Types/>")
            z.writestr("word/document.xml", "<w:document><unclosed>")
        data = buf.getvalue()
    r = users["arjun"].c.post(f"/api/cases/{A}/files", headers=users["arjun"].h, files={"file": (name, data)})
    assert r.status_code == 400, r.text
    assert "could not be read" in r.json()["detail"]


def test_api_answers_with_document_text_are_not_cached(env, users):
    _, main, _ = env.ids["agreement_doc"]
    for url in (f"/api/branches/{main}", f"/api/cases/{A}", "/api/me"):
        r = users["arjun"].get(url)
        assert r.status_code == 200 and r.headers.get("cache-control") == "no-store", url


def test_comment_written_on_another_branch_says_so(env, users):
    _, main, _ = env.ids["agreement_doc"]
    other = mkbranch(users["arjun"], env, "other-draft")
    b = block(users["arjun"], other, "The Seller")
    assert users["arjun"].post(f"/api/branches/{other}/comments", json={"block_id": b["id"], "body": "check this"}).status_code == 200
    here = users["arjun"].get(f"/api/branches/{other}").json()["comments"][0]
    there = users["arjun"].get(f"/api/branches/{main}").json()["comments"][0]
    assert here["location_note"] == ""
    assert "other-draft" in there["location_note"]
