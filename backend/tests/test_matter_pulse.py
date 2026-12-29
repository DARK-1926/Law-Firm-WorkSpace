"""Client questions, confirmed / reopened states and Matter Pulse: written from the SPEC, before the feature exists.

Section numbers below are the spec's. Behaviour is checked through the HTTP API (and the websocket). The database is
opened only where the spec asks for it: immutability, encryption, the upgrade of an existing database.
A missing route also answers 404, so every test that expects a 404 first proves that the route answers 200.
"""
import json
import re
import sqlite3
import uuid

import pytest
from starlette.websockets import WebSocketDisconnect

from app import clock, db, seed as seedmod
from app.blocks import plain
from app.main import app
from conftest import A, B_, R_, Who
from helpers import block, edit, head, mkbranch, new_op

SELLER = "The Seller"
DATE = "This agreement takes effect"
CONF = "Each party shall protect"
FOOTER = "Prepared for review"
PRIYA_PW = "Demo-Priya-2027!"
PRIYA = "Priya Nair"
CAP3, CAP4, CAP5 = "INR 3,000,000", "INR 4,000,000", "INR 5,000,000"
NOTICE_30 = "Either party may end this agreement with 30 days notice."
REFUSED = (401, 403, 404)
CLIENT_KEYS = {"id", "matter", "question", "wording", "asked_by", "asked_at", "answer", "note", "answered_at"}

# the tables a database has before this feature; anything else is new
OLD_TABLES = {
    "firms", "clients", "cases", "users", "sessions", "memberships", "invitations", "login_attempts", "case_keys", "folders",
    "files", "file_versions", "documents", "branches", "revisions", "edit_conflicts", "idempotency_keys", "comments",
    "comment_events", "findings", "finding_corrections", "review_requests", "review_comments", "merge_previews", "approvals",
    "merges", "case_context", "case_ai_services", "ai_requests", "ai_proposals", "ai_pending_replies", "ai_events",
    "audit_log", "tasks", "comment_mentions", "comment_seen",
}


# ---------------------------------------------------------------------------------------------- helpers
def ok(r):
    assert r.status_code == 200, f"{r.request.method} {r.request.url.path}: {r.status_code} {r.text[:300]}"
    return r.json()


def tick(seconds=60):
    clock.advance(seconds)


def main_of(env):
    return env.ids["agreement_doc"][1]


def sign_in_priya(env):
    r = env.client.post("/api/login", json={"username": "priya", "password": PRIYA_PW})
    assert r.status_code == 200, f"the demo client priya cannot sign in: {r.status_code} {r.text}"
    who = object.__new__(Who)
    who.c, who.h, who.id = env.client, {"Authorization": "Bearer " + r.json()["token"]}, r.json()["user"]["id"]
    return who


@pytest.fixture
def priya(env):
    """A callable, so that a missing client account fails the test itself rather than its setup."""
    return lambda: sign_in_priya(env)


def bid_of(u, bid, startswith):
    return block(u, bid, startswith)["id"]


def markup_of(u, bid, blk):
    return next((b["markup"] for b in head(u, bid)["blocks"] if b["id"] == blk), None)


def words(u, bid, blk):
    m = markup_of(u, bid, blk)
    return None if m is None else plain(m)


def change(u, bid, blk, old, new):
    markup = markup_of(u, bid, blk)
    assert old in markup, (old, markup)
    tick()
    res = edit(u, bid, blk, markup.replace(old, new))
    assert res["conflicts"] == [], res
    tick()


def post_op(u, bid, **kw):
    tick()
    res = ok(u.post(f"/api/branches/{bid}/ops", {"op": new_op(**kw)}))
    assert res["conflicts"] == [], res
    tick()
    return res


def insert(u, bid, markup, block_id, after=CONF):
    post_op(u, bid, inserts=[{"block": {"id": block_id, "type": "paragraph", "level": 0, "markup": markup}, "after_id": bid_of(u, bid, after)}])
    return block_id


def delete(u, bid, blk):
    post_op(u, bid, deletes=[{"block_id": blk, "base": markup_of(u, bid, blk)}])


def client_id(users, case=A):
    got = ok(users["maya"].get(f"/api/cases/{case}/clients"))
    mine = [c for c in got if c["name"] == PRIYA]
    assert len(mine) == 1, got
    return mine[0]["id"]


def ask_raw(u, bid, blk, question, wording, cid):
    return u.post(f"/api/branches/{bid}/blocks/{blk}/questions", {"question": question, "wording": wording, "client_id": cid})


def ask(users, bid, blk, question="Do you agree with this wording?", who="arjun"):
    cid = client_id(users)
    tick()
    qid = ok(ask_raw(users[who], bid, blk, question, words(users[who], bid, blk), cid))["id"]
    tick()
    return qid


def answer_raw(p, qid, answer, note=""):
    return p.post(f"/api/client/questions/{qid}/answer", {"answer": answer, "note": note})


def answer(p, qid, ans="yes", note=""):
    tick()
    ok(answer_raw(p, qid, ans, note))
    tick()


def questions(p):
    return ok(p.get("/api/client/questions"))


def apply_review(env, users, source, resolve=None, target=None, merged_by="arjun", stop_before_merge=False):
    """Arjun asks for review, Maya approves, the review is applied. `resolve` = the choice for every conflict."""
    tick()
    rid = ok(users["arjun"].post("/api/reviews", {"source_branch_id": source, "target_branch_id": target or main_of(env),
                                                  "title": "Review " + uuid.uuid4().hex[:6]}))["id"]
    ok(users["arjun"].post(f"/api/reviews/{rid}/submit"))
    pv = ok(users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": {}}))
    if pv["conflicts"]:
        assert resolve, pv["conflicts"]
        res = {c["block_id"]: {"choice": resolve, "reason": "Agreed"} for c in pv["conflicts"]}
        pv = ok(users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": res}))
    tick()
    ok(users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}))
    if not stop_before_merge:
        tick()
        ok(users[merged_by].post(f"/api/reviews/{rid}/merge"))
    tick()
    return rid


def approve_url(bid, blk):
    return f"/api/branches/{bid}/blocks/{blk}/approve"


def approve_clause(users, bid, blk, who="maya"):
    tick()
    ok(users[who].post(approve_url(bid, blk), {"wording": words(users[who], bid, blk)}))
    tick()


def pulse(u, case=A):
    got = ok(u.get(f"/api/cases/{case}/pulse"))
    rows = got["rows"]
    assert got["counts"] == {
        "waiting_client": sum(r["client"]["state"] == "waiting" for r in rows),
        "confirmed": sum(r["client"]["state"] == "confirmed" for r in rows),
        "reopened": sum(r["client"]["state"] == "reopened" or r["partner"]["state"] == "reopened" for r in rows),
        "differs": sum(bool(r["differs"]) for r in rows),
    }, got
    return got


def row_or_none(users, blk, who="maya"):
    got = [r for r in pulse(users[who])["rows"] if r["block_id"] == blk]
    assert len(got) <= 1, got
    return got[0] if got else None


def row(users, blk, who="maya"):
    r = row_or_none(users, blk, who)
    assert r is not None, f"no pulse row for {blk}: {pulse(users[who])}"
    return r


def states(r):
    return r["client"]["state"], r["partner"]["state"]


def acts(r):
    return sorted((n["who"], n["action"]) for n in r["next"])


def clause_items(u):
    return [i for i in ok(u.get(f"/api/cases/{A}"))["for_you"] if i["kind"] == "clause"]


def add_instruction(users, text):
    return ok(users["maya"].post(f"/api/cases/{A}/context", {"text": text, "source": "client email"}))["id"]


def check_items(u, bid, cid):
    return [i for i in ok(u.get(f"/api/branches/{bid}/instruction-check"))["items"] if i["instruction_id"] == cid]


def check_item(u, bid, cid, kind):
    got = [i for i in check_items(u, bid, cid) if i["kind"] == kind]
    assert len(got) == 1, got
    return got[0]


def context_item(u, cid):
    return next(c for c in ok(u.get(f"/api/cases/{A}"))["context"] if c["id"] == cid)


def story_entries(u, bid, blk):
    return ok(u.get(f"/api/branches/{bid}/blocks/{blk}/story"))["entries"]


def tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def dump(conn, names):
    return {t: sorted(repr(tuple(r)) for r in conn.execute(f'SELECT * FROM "{t}"')) for t in names}


# ============================================================================================== 1. a client user
def test_1_priya_signs_in_and_is_marked_as_a_client(env, priya):
    p = priya()
    assert seedmod.PASSWORDS.get("priya") == PRIYA_PW
    me = ok(p.get("/api/me"))
    assert me["cases"] == [] and me["is_client"] is True
    assert me["user"]["name"] == PRIYA and me["user"]["username"] == "priya"
    assert env.client.get("/api/health", headers=p.h).status_code == 200
    assert p.post("/api/logout").status_code == 200
    assert p.get("/api/me").status_code == 401


def test_1_everyone_else_is_not_a_client(env, users):
    for name, u in users.items():
        me = ok(u.get("/api/me"))
        assert me.get("is_client") is False, name
    assert ok(users["maya"].get("/api/me"))["cases"], "a firm member keeps the cases"


def test_1_a_client_is_not_a_case_member_and_has_an_own_firm(env, users, priya, conn):
    p = priya()
    assert conn.execute("SELECT COUNT(*) c FROM memberships WHERE user_id=?", (p.id,)).fetchone()["c"] == 0
    firm = conn.execute("SELECT firm_id FROM users WHERE id=?", (p.id,)).fetchone()["firm_id"]
    assert firm not in {r["firm_id"] for r in conn.execute("SELECT firm_id FROM cases")}
    assert firm not in {r["firm_id"] for r in conn.execute("SELECT firm_id FROM users WHERE id<>?", (p.id,))}
    assert conn.execute("SELECT 1 FROM firms WHERE id=?", (firm,)).fetchone()
    for case in (A, R_):
        assert PRIYA not in users["maya"].get(f"/api/cases/{case}/team").text
        assert PRIYA not in [m["name"] for m in ok(users["maya"].get(f"/api/cases/{case}"))["team"]]
    before = conn.execute("SELECT COUNT(*) c FROM tasks").fetchone()["c"]
    r = users["maya"].post(f"/api/cases/{A}/tasks", {"title": "For the client", "assignee_id": p.id})
    assert 400 <= r.status_code < 500, r.text
    assert conn.execute("SELECT COUNT(*) c FROM tasks").fetchone()["c"] == before


def test_1_2_who_can_list_the_clients_of_a_case(env, users, priya):
    for who in ("maya", "arjun", "nisha"):
        got = ok(users[who].get(f"/api/cases/{A}/clients"))
        assert len(got) == 1 and set(got[0]) == {"id", "name"} and got[0]["name"] == PRIYA, got
    assert ok(users["maya"].get(f"/api/cases/{R_}/clients")) == [], "priya is the contact of one case only"
    assert ok(users["leena"].get(f"/api/cases/{B_}/clients")) == []
    r = users["kabir"].get(f"/api/cases/{A}/clients")
    assert r.status_code == 403 and PRIYA not in r.text, r.text
    for who, case in (("leena", A), ("nisha", R_)):
        r = users[who].get(f"/api/cases/{case}/clients")
        assert r.status_code == 404 and PRIYA not in r.text, r.text
    r = priya().get(f"/api/cases/{A}/clients")
    assert r.status_code in REFUSED, r.text


def test_1_add_demo_client_again_changes_nothing(env, priya, conn):
    assert hasattr(seedmod, "add_demo_client"), "app.seed.add_demo_client is missing"
    before = dump(conn, tables(conn))
    seedmod.add_demo_client(conn)
    seedmod.add_demo_client(conn)
    assert dump(conn, tables(conn)) == before
    priya()


def _everything_the_client_must_not_reach(env, users, p):
    """One real thing of every kind, so that a route without a permission check would succeed."""
    maya, arjun, nisha = users["maya"], users["arjun"], users["nisha"]
    main, (did, _, first_rev) = main_of(env), env.ids["agreement_doc"]
    cap, conf, date = (bid_of(arjun, main, s) for s in (SELLER, CONF, DATE))
    side = mkbranch(arjun, env, "sweep-merged")
    change(arjun, side, date, "15 June 2027", "1 July 2027")
    merged = apply_review(env, users, side)
    side2 = mkbranch(arjun, env, "sweep-open")
    change(arjun, side2, cap, "3,000,000", "4,000,000")
    open_rid = ok(arjun.post("/api/reviews", {"source_branch_id": side2, "target_branch_id": main, "title": "Open one"}))["id"]
    ok(arjun.post(f"/api/reviews/{open_rid}/submit"))
    preview = ok(arjun.post(f"/api/reviews/{open_rid}/preview", {"resolutions": {}}))["id"]
    side3 = mkbranch(arjun, env, "sweep-conflict")
    original = markup_of(arjun, side3, conf)
    edit(arjun, side3, conf, original.replace("three years", "four years"), base=original)
    conflict = edit(nisha, side3, conf, original.replace("three years", "five years"), base=original)["conflicts"][0]
    comment = ok(maya.post(f"/api/branches/{main}/comments", {"block_id": cap, "body": "Firm note"}))["id"]
    context = add_instruction(users, "The liability cap must be INR 9,000,000.")
    task = ok(maya.post(f"/api/cases/{A}/tasks", {"title": "Sweep task", "assignee_id": arjun.id}))["id"]
    folder = ok(arjun.post(f"/api/cases/{A}/folders", {"name": "Sweep folder"}))["id"]
    correction = ok(maya.post(f"/api/cases/{A}/corrections", {"kind": "liability_cap", "value": "3000000", "note": ""}))["id"]
    ai = ok(arjun.post(f"/api/branches/{main}/ai", {"block_id": cap, "start": 0, "end": 10, "instruction": "Shorter", "demo_mode": "NORMAL"}))["id"]
    conn = db.connect()
    email = conn.execute("SELECT email FROM users WHERE id=?", (p.id,)).fetchone()["email"]
    conn.close()
    invite = ok(maya.post(f"/api/cases/{A}/invitations", {"email": email, "role": "invited_reviewer"}))
    qid = ask(users, main, cap)
    pdf = env.ids["02_commercial_terms.pdf"]
    by_segment = {
        "cases": A, "tasks": task, "invitations": invite["id"], "members": arjun.id, "files": pdf["file_id"], "folders": folder,
        "file-versions": pdf["version_id"], "corrections": correction, "branches": main, "blocks": cap, "revisions": first_rev,
        "compare": first_rev, "documents": did, "conflicts": conflict, "comments": comment, "reviews": merged, "ai": ai,
        "context": context, "clients": client_id(users), "questions": qid,
    }
    wording = words(arjun, main, cap)
    bodies = {
        ("POST", "/api/cases/{}/tasks"): {"title": "x", "assignee_id": arjun.id},
        ("PATCH", "/api/tasks/{}"): {"done": True},
        ("POST", "/api/cases/{}/invitations"): {"email": "someone@example.com", "role": "editor"},
        ("POST", "/api/invitations/accept"): {"token": invite["token"]},
        ("PATCH", "/api/cases/{}/members/{}"): {"role": "editor"},
        ("POST", "/api/cases/{}/folders"): {"name": "x"},
        ("POST", "/api/files/{}/move"): {"parent_id": None},
        ("POST", "/api/folders/{}/move"): {"parent_id": None},
        ("POST", "/api/files/{}/rename"): {"name": "x"},
        ("POST", "/api/folders/{}/rename"): {"name": "x"},
        ("POST", "/api/files/{}/review-source"): {"on": True},
        ("POST", "/api/files/{}/archive"): {"on": True},
        ("POST", "/api/files/{}/import"): {"name": "x"},
        ("POST", "/api/cases/{}/corrections"): {"kind": "liability_cap", "value": "1", "note": ""},
        ("POST", "/api/branches/{}/ops"): {"op": new_op(changes=[{"block_id": cap, "base": markup_of(arjun, main, cap), "new": "Client text"}])},
        ("POST", "/api/branches/{}/versions"): {"note": "x"},
        ("POST", "/api/documents/{}/branches"): {"name": "client-copy", "from_branch_id": main},
        ("POST", "/api/branches/{}/restore"): {"revision_id": first_rev},
        ("POST", "/api/conflicts/{}/resolve"): {"choice": "current"},
        ("POST", "/api/branches/{}/comments"): {"block_id": cap, "body": "x"},
        ("POST", "/api/comments/{}/replies"): {"body": "x"},
        ("POST", "/api/reviews"): {"source_branch_id": side3, "target_branch_id": main, "title": "x"},
        ("POST", "/api/reviews/{}/comments"): {"body": "x"},
        ("POST", "/api/reviews/{}/preview"): {"resolutions": {}},
        ("POST", "/api/reviews/{}/approve"): {"preview_id": preview},
        ("POST", "/api/branches/{}/ai"): {"block_id": cap, "start": 0, "end": 10, "instruction": "x"},
        ("POST", "/api/ai/{}/feedback"): {"text": "x"},
        ("POST", "/api/cases/{}/context"): {"text": "x", "source": "y"},
        ("PUT", "/api/context/{}"): {"text": "x", "source": "y"},
        ("PUT", "/api/cases/{}/ai-services"): {"provider": "demo", "allowed": True},
        ("POST", "/api/branches/{}/blocks/{}/questions"): {"question": "x", "wording": wording, "client_id": client_id(users)},
        ("POST", "/api/branches/{}/blocks/{}/approve"): {"wording": wording},
    }
    # reviews that are still open are the ones whose routes would change something
    overrides = {("POST", f"/api/reviews/{{}}/{what}"): open_rid for what in ("submit", "comments", "preview", "approve", "merge")}
    return by_segment, bodies, overrides


def _routes():
    found = set()
    for r in app.routes:
        for m in getattr(r, "methods", None) or ():
            if getattr(r, "path", "").startswith("/api/") and m != "HEAD":
                found.add((m, r.path))
    for path, methods in app.openapi()["paths"].items():                # also covers routes added through a router
        found |= {(m.upper(), path) for m in methods if path.startswith("/api/")}
    return sorted(found)


def _url(path, by_segment, override):
    parts = path.split("/")
    template = list(parts)
    for i, part in enumerate(template):
        if part.startswith("{"):
            before = template[i - 1]
            if before.startswith("{"):
                parts[i] = "resolved"                                   # /comments/{cid}/{state}
            elif override and before == "reviews":
                parts[i] = override
            else:
                parts[i] = by_segment.get(before, "x")
    return "/".join(parts)


def test_1_the_client_is_locked_out_of_every_other_route(env, users, priya, conn):
    p = priya()
    by_segment, bodies, overrides = _everything_the_client_must_not_reach(env, users, p)
    allowed = {"/api/login", "/api/logout", "/api/me", "/api/health", "/api/client/questions", "/api/client/questions/{}/answer"}
    routes = [(m, path, re.sub(r"\{[^}]*\}", "{}", path)) for m, path in _routes()]
    have = {(m, norm) for m, _, norm in routes}
    for new in (("GET", "/api/cases/{}/pulse"), ("GET", "/api/cases/{}/clients"), ("DELETE", "/api/cases/{}/clients/{}"),
                ("POST", "/api/branches/{}/blocks/{}/questions"), ("POST", "/api/branches/{}/blocks/{}/approve")):
        assert new in have, f"route missing: {new}"

    skip = ("sessions", "login_attempts", "audit_log")
    before = dump(conn, tables(conn) - set(skip))
    secrets = ("Sahyadri", "Seller", "INR", "Sweep", "Firm note", "Open one")
    bad, swept = [], 0
    for method, path, norm in routes:
        if norm in allowed:
            continue
        url = _url(path, by_segment, overrides.get((method, norm)))
        if norm == "/api/search":
            url += "?q=Seller"
        kwargs = {"headers": p.h}
        if method == "POST" and norm in ("/api/cases/{}/files", "/api/files/{}/versions"):
            kwargs["files"] = {"file": ("note.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")}
        elif (method, norm) in bodies:
            kwargs["json"] = bodies[(method, norm)]
        r = env.client.request(method, url, **kwargs)
        swept += 1
        refused = REFUSED + ((400,) if norm == "/api/invitations/accept" else ())
        if r.status_code not in refused or any(s in r.text for s in secrets):
            bad.append((method, url, r.status_code, r.text[:120]))
    assert swept >= 70, swept
    assert not bad, "routes that do not refuse the client:\n" + "\n".join(map(str, bad))
    assert dump(conn, tables(conn) - set(skip)) == before, "a refused request changed data"
    assert ok(p.get("/api/me"))["cases"] == []

    # the ids above are real: the partner can read them
    for method, path, norm in routes:
        if method != "GET" or norm in allowed or norm in ("/api/search", "/api/file-versions/{}/preview"):
            continue
        r = users["maya"].get(_url(path, by_segment, None))
        assert r.status_code == 200, (path, r.status_code, r.text[:200])


def _drain(ws, message):
    """Send one message, then a ping; return everything the server said before the pong (None = it hung up)."""
    got = []
    try:
        ws.send_text(json.dumps(message))
        ws.send_text(json.dumps({"type": "ping", "t": 1}))
        for _ in range(20):
            m = json.loads(ws.receive_text())
            if m["type"] == "pong":
                return got
            got.append(m)
    except (WebSocketDisconnect, RuntimeError):
        return got or None
    raise AssertionError(got)


def test_1_the_websocket_lets_a_client_sign_in_but_not_read_or_write(env, users, priya, conn):
    p = priya()
    main = main_of(env)
    cap = bid_of(users["arjun"], main, SELLER)
    markup = markup_of(users["arjun"], main, cap)
    side = mkbranch(users["arjun"], env, "ws-side")
    n = conn.execute("SELECT COUNT(*) c FROM revisions").fetchone()["c"]
    for bid in (main, side, env.ids["note_doc"][1]):
        for message in ({"type": "subscribe", "branch_id": bid},
                        {"type": "op", "branch_id": bid, "op": new_op(changes=[{"block_id": cap, "base": markup, "new": "Client text"}])}):
            with env.client.websocket_connect("/ws") as ws:
                ws.send_text(json.dumps({"type": "auth", "token": p.h["Authorization"][7:]}))
                assert json.loads(ws.receive_text())["type"] == "auth_ok"
                got = _drain(ws, message)
                if got is None:
                    continue                                            # the connection was closed: refused
                assert got and {m["type"] for m in got} <= {"error", "access_revoked", "op_rejected"}, got
                assert "Seller" not in json.dumps(got)
    assert conn.execute("SELECT COUNT(*) c FROM revisions").fetchone()["c"] == n
    assert markup_of(users["arjun"], main, cap) == markup


# ============================================================================================== 2. asking
def test_2_a_partner_or_editor_can_ask(env, users, priya):
    p, main = priya(), main_of(env)
    cid = client_id(users)
    for who, start in (("maya", SELLER), ("arjun", DATE), ("nisha", CONF)):
        blk = bid_of(users[who], main, start)
        tick()
        got = ok(ask_raw(users[who], main, blk, f"Question from {who}?", words(users[who], main, blk), cid))
        assert set(got) == {"id"}
    assert [q["question"] for q in questions(p)] == ["Question from nisha?", "Question from arjun?", "Question from maya?"]


def test_2_who_may_not_ask(env, users, priya, conn):
    p, main = priya(), main_of(env)
    cid = client_id(users)
    cap, date = bid_of(users["arjun"], main, SELLER), bid_of(users["arjun"], main, DATE)
    ok(ask_raw(users["arjun"], main, date, "Control?", words(users["arjun"], main, date), cid))
    wording = words(users["arjun"], main, cap)
    for u, expected in ((users["kabir"], (403,)), (users["leena"], (404,)), (p, REFUSED)):
        r = ask_raw(u, main, cap, "Not allowed?", wording, cid)
        assert r.status_code in expected, r.text
    assert [q["question"] for q in questions(p)] == ["Control?"]


def test_2_the_wording_must_be_the_saved_plain_text_of_that_copy(env, users, priya):
    p, main = priya(), main_of(env)
    cid, a = client_id(users), users["arjun"]
    cap, foot = bid_of(a, main, SELLER), bid_of(a, main, FOOTER)
    change(a, main, cap, CAP3, f"<b>{CAP3}</b>")
    side = mkbranch(a, env, "side")
    change(a, side, cap, "3,000,000", "4,000,000")

    r = ask_raw(a, main, cap, "Markup?", markup_of(a, main, cap), cid)
    assert r.status_code == 409, r.text
    r = ask_raw(a, main, cap, "Side words on main?", words(a, side, cap), cid)
    assert r.status_code == 409, r.text
    r = ask_raw(a, side, cap, "Main words on side?", words(a, main, cap), cid)
    assert r.status_code == 409, r.text
    assert questions(p) == []
    ok(ask_raw(a, side, cap, "Side?", words(a, side, cap), cid))
    assert "&amp;" in markup_of(a, main, foot) and "&amp;" not in words(a, main, foot)
    tick()
    ok(ask_raw(a, main, foot, "Ampersand?", words(a, main, foot), cid))
    assert [q["wording"] for q in questions(p)] == [words(a, main, foot), words(a, side, cap)]


def test_2_bad_input_is_400(env, users, priya):
    p, main = priya(), main_of(env)
    cid, a = client_id(users), users["arjun"]
    cap = bid_of(a, main, SELLER)
    wording = words(a, main, cap)
    for question, who_to in (("", cid), ("   \n ", cid), ("q" * 501, cid), ("Fine?", "no_such_client"), ("Fine?", users["maya"].id)):
        r = ask_raw(a, main, cap, question, wording, who_to)
        assert r.status_code == 400, (question[:10], who_to, r.status_code, r.text)
    assert questions(p) == []
    ok(ask_raw(a, main, cap, "q" * 500, wording, cid))
    assert questions(p)[0]["question"] == "q" * 500


def test_2_a_block_that_is_not_on_that_copy_is_404(env, users, priya):
    priya()
    main, a = main_of(env), users["arjun"]
    cid = client_id(users)
    side = mkbranch(a, env, "side")
    insert(a, side, "Only on the side copy.", "b_side_only")
    ok(ask_raw(a, side, "b_side_only", "Control?", "Only on the side copy.", cid))
    other = head(a, env.ids["note_doc"][1])["blocks"][0]
    for blk, wording in (("b_side_only", "Only on the side copy."), ("b_none", "x"), (other["id"], plain(other["markup"]))):
        r = ask_raw(a, main, blk, "Where?", wording, cid)
        assert r.status_code == 404, (blk, r.text)
    r = ask_raw(a, "br_none", bid_of(a, main, SELLER), "Where?", "x", cid)
    assert r.status_code == 404, r.text


def test_2_a_client_of_another_case_cannot_be_asked(env, users, priya):
    priya()
    cid = client_id(users)
    m = users["maya"]
    doc = ok(m.post(f"/api/files/{env.ids['08_aravali_restricted_dispute.pdf']['file_id']}/import", {"name": "Aravali brief"}))
    b = head(m, doc["branch_id"])["blocks"][0]
    r = ask_raw(m, doc["branch_id"], b["id"], "Fine?", plain(b["markup"]), cid)
    assert r.status_code == 400, r.text


def test_2_asking_again_while_unanswered(env, users, priya):
    p, main = priya(), main_of(env)
    a, cid = users["arjun"], client_id(users)
    cap = bid_of(a, main, SELLER)
    first = ask(users, main, cap, "First?")
    side = mkbranch(a, env, "same-words")
    for bid, who, question in ((main, "arjun", "First?"), (main, "maya", "A different question?"), (side, "arjun", "From the side copy?")):
        r = ask_raw(users[who], bid, cap, question, words(a, bid, cap), cid)
        assert r.status_code == 400, (question, r.text)
    assert [q["id"] for q in questions(p)] == [first]

    change(a, main, cap, "3,000,000", "4,000,000")
    second = ask(users, main, cap, "Second?")
    assert [q["id"] for q in questions(p)] == [second], "the older unanswered question is withdrawn"
    r = answer_raw(p, first, "yes")
    assert r.status_code == 409, r.text

    change(a, side, cap, "3,000,000", "5,000,000")                      # same document and clause, another copy
    third = ask(users, side, cap, "Third?")
    assert [q["id"] for q in questions(p)] == [third]
    assert answer_raw(p, second, "yes").status_code == 409
    r = row(users, cap)
    assert (r["client"]["question_id"], r["client"]["state"], r["client"]["confirmed_wording"]) == (third, "waiting", None)


def test_2_the_same_wording_can_be_asked_again_after_an_answer(env, users, priya):
    p, main = priya(), main_of(env)
    cap = bid_of(users["arjun"], main, SELLER)
    first = ask(users, main, cap)
    answer(p, first, "no")
    second = ask(users, main, cap)
    assert [(q["id"], q["answer"]) for q in questions(p)] == [(second, None), (first, "no")]


# ============================================================================================== 3. the client's side
def test_3_the_list_holds_exactly_the_allowed_fields_and_nothing_else(env, users, priya):
    p, main = priya(), main_of(env)
    a = users["arjun"]
    cap, date = bid_of(a, main, SELLER), bid_of(a, main, DATE)
    assert questions(p) == []
    add_instruction(users, "SECRETINSTRUCTION: the liability cap must be INR 9,000,000.")
    ok(users["maya"].post(f"/api/branches/{main}/comments", {"block_id": cap, "body": "SECRETCOMMENT", "internal": False}))
    side = mkbranch(a, env, "SECRETCOPYNAME")
    wording = words(a, side, cap)
    first = ask(users, side, cap, "About the cap?")
    second = ask(users, main, date, "About the date?", who="maya")
    change(a, main, cap, "shall not exceed", "SECRETDRAFT shall not exceed")
    change(a, side, cap, "shall not exceed", "SECRETDRAFT shall not exceed")

    r = p.get("/api/client/questions")
    got = ok(r)
    assert [q["id"] for q in got] == [second, first], "newest first"
    for q in got:
        assert set(q) == CLIENT_KEYS, set(q) ^ CLIENT_KEYS
        assert q["answer"] is None and q["answered_at"] is None and not q["note"]
        assert "Sahyadri acquisition" in q["matter"] and q["asked_at"]
    assert (got[1]["question"], got[1]["wording"], got[1]["asked_by"]) == ("About the cap?", wording, "Arjun Rao")
    assert got[0]["asked_by"] == "Maya Sen"
    assert "SECRET" not in r.text
    for name, u in users.items():
        assert questions(u) == [], name


@pytest.mark.parametrize("ans,note", [("yes", ""), ("no", "Too high"), ("clarify", "Which liability?"), ("yes", "Happy with it")])
def test_3_an_answer_is_stored_and_shown(env, users, priya, ans, note):
    p, main = priya(), main_of(env)
    qid = ask(users, main, bid_of(users["arjun"], main, SELLER))
    answer(p, qid, ans, note)
    [q] = questions(p)
    assert set(q) == CLIENT_KEYS
    assert (q["id"], q["answer"], q["note"] or "") == (qid, ans, note)
    assert q["answered_at"]


def test_3_only_the_client_who_was_asked_can_answer(env, users, priya):
    p, main = priya(), main_of(env)
    qid = ask(users, main, bid_of(users["arjun"], main, SELLER))
    for name, u in users.items():
        r = answer_raw(u, qid, "yes")
        assert r.status_code == 404, (name, r.text)
    assert questions(p)[0]["answer"] is None
    r = answer_raw(p, "no_such_question", "yes")
    assert r.status_code == 404, r.text
    answer(p, qid)
    r = answer_raw(users["maya"], qid, "no")
    assert r.status_code == 404, r.text


def test_3_an_answer_is_given_once(env, users, priya):
    p, main = priya(), main_of(env)
    qid = ask(users, main, bid_of(users["arjun"], main, SELLER))
    answer(p, qid, "yes")
    for ans, note in (("yes", ""), ("no", "Changed my mind")):
        r = answer_raw(p, qid, ans, note)
        assert r.status_code == 409, r.text
    assert questions(p)[0]["answer"] == "yes"


def test_3_bad_answers_are_400(env, users, priya):
    p, main = priya(), main_of(env)
    qid = ask(users, main, bid_of(users["arjun"], main, SELLER))
    for ans, note in (("clarify", ""), ("clarify", "  \n "), ("maybe", ""), ("", ""), ("yes", "n" * 501), ("clarify", "n" * 501)):
        r = answer_raw(p, qid, ans, note)
        assert r.status_code == 400, (ans, len(note), r.status_code, r.text)
    assert questions(p)[0]["answer"] is None
    answer(p, qid, "clarify", "n" * 500)
    assert questions(p)[0]["note"] == "n" * 500


def test_3_the_answer_is_about_the_wording_that_was_asked(env, users, priya):
    p, main = priya(), main_of(env)
    a = users["arjun"]
    cap = bid_of(a, main, SELLER)
    asked = words(a, main, cap)
    qid = ask(users, main, cap)
    change(a, main, cap, "3,000,000", "4,000,000")
    assert questions(p)[0]["wording"] == asked
    answer(p, qid, "yes")
    assert questions(p)[0]["wording"] == asked
    assert row(users, cap)["client"]["confirmed_wording"] == asked


def test_3_a_stored_answer_cannot_be_updated_or_deleted(env, users, priya, conn):
    p, main = priya(), main_of(env)
    qid = ask(users, main, bid_of(users["arjun"], main, SELLER))
    new = tables(conn) - OLD_TABLES
    assert new, "no table for the questions and answers"

    def keys_of(t):
        return [c["name"] for c in conn.execute(f'PRAGMA table_info("{t}")') if c["pk"]] or ["rowid"]

    def rows():
        out = {}
        for t in new:
            keys = keys_of(t)
            for r in conn.execute(f'SELECT {"rowid AS rowid, " if keys == ["rowid"] else ""}* FROM "{t}"'):
                out[(t, tuple(r[k] for k in keys))] = dict(r)
        return out

    before = rows()
    answer(p, qid, "no", "Because")
    after = rows()
    stored = {k: v for k, v in after.items() if before.get(k) != v and qid in [x for x in v.values() if isinstance(x, str)]}
    assert stored, "the answer is not stored in a new table next to the id of its question"
    # where the row holding the answer word can be told apart, only that row is held to the rule (not, say, a status flag)
    holds_word = {k: v for k, v in stored.items() if "no" in [v[c] for c in v if (before.get(k) or {}).get(c) != v[c]]}
    stored = holds_word or stored

    raw = sqlite3.connect(str(env.tmp / "workspace.db"), isolation_level=None)
    raw.execute("PRAGMA foreign_keys=OFF")
    try:
        for (t, key), values in stored.items():
            keys = keys_of(t)
            where = " AND ".join(f'"{k}"=?' for k in keys)
            old = before.get((t, key))
            cols = [c for c in values if c != "rowid" and c not in keys and (old is None or old[c] != values[c])]
            assert cols
            for col in cols:
                v = values[col]
                other = "x" if v is None else v + "x" if isinstance(v, str) else v + b"x" if isinstance(v, bytes) else v + 1
                with pytest.raises(sqlite3.DatabaseError):
                    raw.execute(f'UPDATE "{t}" SET "{col}"=? WHERE {where}', (other, *key))
            with pytest.raises(sqlite3.DatabaseError):
                raw.execute(f'DELETE FROM "{t}" WHERE {where}', key)
    finally:
        raw.close()
    assert rows() == after
    assert (questions(p)[0]["answer"], questions(p)[0]["note"]) == ("no", "Because")


def test_2_3_removing_a_client(env, users, priya):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    cap, date = bid_of(a, main, SELLER), bid_of(a, main, DATE)
    answered = ask(users, main, cap, "Cap?")
    answer(p, answered, "yes")
    waiting = ask(users, main, date, "Date?")
    cid = client_id(users)
    url = f"/api/cases/{A}/clients/{cid}"
    for who, code in (("arjun", 403), ("nisha", 403), ("kabir", 403), ("leena", 404)):
        r = users[who].delete(url)
        assert r.status_code == code, (who, r.text)
    assert p.delete(url).status_code in REFUSED
    assert len(questions(p)) == 2

    tick()
    ok(m.delete(url))
    assert questions(p) == []
    for qid in (waiting, answered):
        r = answer_raw(p, qid, "yes")
        assert r.status_code == 404, r.text
    assert ok(m.get(f"/api/cases/{A}/clients")) == []
    r = ask_raw(a, main, bid_of(a, main, CONF), "Still there?", words(a, main, bid_of(a, main, CONF)), cid)
    assert r.status_code == 400, r.text
    got = row(users, cap)
    assert got["client"]["state"] == "confirmed" and got["client"]["question_id"] == answered, "the firm still sees past answers"
    assert "client_answered" in [e["kind"] for e in story_entries(m, main, cap)]


# ============================================================================================== 4 and 5. approval, pulse
def test_5_a_seeded_case_has_an_empty_pulse(env, users):
    assert ok(users["maya"].get(f"/api/cases/{A}/pulse")) == {
        "rows": [], "counts": {"waiting_client": 0, "confirmed": 0, "reopened": 0, "differs": 0}}


def test_5_who_may_read_the_pulse(env, users, priya):
    for who in ("maya", "arjun", "nisha"):
        pulse(users[who])
    assert pulse(users["maya"], R_)["rows"] == []
    r = users["kabir"].get(f"/api/cases/{A}/pulse")
    assert r.status_code == 403, r.text
    for who, case in (("leena", A), ("nisha", R_), ("maya", B_)):
        r = users[who].get(f"/api/cases/{case}/pulse")
        assert r.status_code == 404, (who, r.text)
    r = priya().get(f"/api/cases/{A}/pulse")
    assert r.status_code in REFUSED, r.text


def test_5_a_waiting_question(env, users, priya):
    p, main = priya(), main_of(env)
    a = users["arjun"]
    cap = bid_of(a, main, SELLER)
    qid = ask(users, main, cap, "Is the cap right?")
    r = row(users, cap)
    assert {"document_id", "document", "branch_id", "block_id", "wording", "client", "partner", "differs", "next"} <= set(r)
    assert (r["document_id"], r["document"], r["branch_id"]) == (env.ids["agreement_doc"][0], "Sahyadri acquisition agreement", main)
    assert r["wording"] == words(a, main, cap)
    c, partner = r["client"], r["partner"]
    assert {"state", "question_id", "question", "by", "at", "note", "confirmed_wording"} <= set(c)
    assert (c["state"], c["question_id"], c["question"], c["confirmed_wording"]) == ("waiting", qid, "Is the cap right?", None)
    assert {"state", "by", "at", "approved_wording"} <= set(partner)
    assert (partner["state"], partner["approved_wording"]) == ("not_approved", None) and not partner["by"]
    assert r["differs"] == []
    [n] = r["next"]
    assert set(n) == {"who_id", "who", "action"} and (n["who"], n["action"]) == (PRIYA, "answer")
    assert n["who_id"] in (p.id, client_id(users))
    assert pulse(a)["counts"] == {"waiting_client": 1, "confirmed": 0, "reopened": 0, "differs": 0}
    assert len(pulse(a)["rows"]) == 1


@pytest.mark.parametrize("ans,state,note", [("no", "declined", "Too low"), ("clarify", "clarify", "Per year or in total?")])
def test_5_declined_and_clarify_wait_for_the_person_who_asked(env, users, priya, ans, state, note):
    p, main = priya(), main_of(env)
    cap = bid_of(users["arjun"], main, SELLER)
    qid = ask(users, main, cap, who="arjun")
    answer(p, qid, ans, note)
    r = row(users, cap)
    c = r["client"]
    assert (c["state"], c["question_id"], c["by"], c["note"], c["confirmed_wording"]) == (state, qid, PRIYA, note, None)
    assert c["at"]
    assert r["next"] == [{"who_id": users["arjun"].id, "who": "Arjun Rao", "action": "reply"}]


def test_5_confirmed_waits_for_each_partner_and_then_for_no_one(env, users, priya):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    cap = bid_of(a, main, SELLER)
    wording = words(a, main, cap)
    answer(p, ask(users, main, cap), "yes")
    r = row(users, cap)
    assert states(r) == ("confirmed", "not_approved")
    assert (r["client"]["confirmed_wording"], r["client"]["by"]) == (wording, PRIYA)
    assert r["next"] == [{"who_id": m.id, "who": "Maya Sen", "action": "approve"}]
    assert pulse(m)["counts"]["confirmed"] == 1

    ok(m.patch(f"/api/cases/{A}/members/{users['nisha'].id}", {"role": "partner"}))
    r = row(users, cap)
    assert sorted((n["who_id"], n["who"], n["action"]) for n in r["next"]) == sorted(
        [(m.id, "Maya Sen", "approve"), (users["nisha"].id, "Nisha Verma", "approve")])

    approve_clause(users, main, cap, who="nisha")
    r = row(users, cap)
    assert states(r) == ("confirmed", "approved") and r["next"] == []
    assert (r["partner"]["by"], r["partner"]["approved_wording"]) == ("Nisha Verma", wording)
    assert r["partner"]["at"]


def test_5_reopened_and_confirmed_again_when_the_text_comes_back(env, users, priya):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    cap = bid_of(a, main, SELLER)
    wording = words(a, main, cap)
    answer(p, ask(users, main, cap, who="arjun"), "yes")
    approve_clause(users, main, cap)

    change(a, main, cap, "3,000,000", "4,000,000")
    r = row(users, cap)
    assert states(r) == ("reopened", "reopened")
    assert r["wording"] == words(a, main, cap) != wording
    assert (r["client"]["confirmed_wording"], r["partner"]["approved_wording"]) == (wording, wording)
    assert acts(r) == [("Arjun Rao", "ask_again"), ("Maya Sen", "approve")]
    assert pulse(m)["counts"] == {"waiting_client": 0, "confirmed": 0, "reopened": 1, "differs": 0}

    change(a, main, cap, "4,000,000", "3,000,000")
    r = row(users, cap)
    assert states(r) == ("confirmed", "approved") and r["next"] == []


def test_5_formatting_moving_and_other_clauses_change_no_state(env, users, priya):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    cap, date, foot = (bid_of(a, main, s) for s in (SELLER, DATE, FOOTER))
    answer(p, ask(users, main, cap), "yes")
    approve_clause(users, main, cap)

    def same():
        r = row(users, cap)
        assert states(r) == ("confirmed", "approved") and r["next"] == [], r
        assert [x["block_id"] for x in pulse(m)["rows"]] == [cap]

    change(a, main, cap, CAP3, f"<b><i>{CAP3}</i></b>")
    same()
    post_op(a, main, moves=[{"block_id": cap, "after_id": foot}])
    assert [b["id"] for b in head(a, main)["blocks"]][-1] == cap
    same()
    change(a, main, date, "15 June 2027", "1 July 2027")
    same()


def test_5_wording_that_has_not_reached_the_official_copy(env, users, priya):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    cap = bid_of(a, main, SELLER)
    side = mkbranch(a, env, "side")
    change(a, side, cap, "3,000,000", "4,000,000")
    wording = words(a, side, cap)
    answer(p, ask(users, side, cap, who="arjun"), "yes")

    r = row(users, cap)
    assert states(r) == ("not_in_official", "not_approved")
    assert (r["branch_id"], r["wording"], r["client"]["confirmed_wording"]) == (main, words(a, main, cap), wording)
    assert r["next"] == [{"who_id": a.id, "who": "Arjun Rao", "action": "send_for_review"}]
    assert pulse(m)["counts"] == {"waiting_client": 0, "confirmed": 0, "reopened": 0, "differs": 0}

    apply_review(env, users, side)
    r = row(users, cap)
    assert states(r) == ("confirmed", "approved") and r["next"] == []

    change(a, main, cap, "4,000,000", "5,000,000")
    r = row(users, cap)
    assert states(r) == ("reopened", "reopened")
    change(a, main, cap, "5,000,000", "4,000,000")
    r = row(users, cap)
    assert states(r) == ("confirmed", "approved")


def test_5_reopened_even_if_nobody_looked_while_the_official_copy_held_the_wording(env, users, priya):
    p, main = priya(), main_of(env)
    a = users["arjun"]
    cap = bid_of(a, main, SELLER)
    side = mkbranch(a, env, "side")
    change(a, side, cap, "3,000,000", "4,000,000")
    answer(p, ask(users, side, cap), "yes")
    change(a, main, cap, "3,000,000", "4,000,000")                      # typed straight into the official copy
    change(a, main, cap, "4,000,000", "5,000,000")
    r = row(users, cap)
    assert r["client"]["state"] == "reopened", r


def test_5_a_yes_to_wording_the_official_copy_had_already_left(env, users, priya):
    p, main = priya(), main_of(env)
    a = users["arjun"]
    cap = bid_of(a, main, SELLER)
    qid = ask(users, main, cap)                                         # held when asked, not since the answer
    change(a, main, cap, "3,000,000", "4,000,000")
    answer(p, qid, "yes")
    r = row(users, cap)
    assert r["client"]["state"] == "not_in_official", r
    assert acts(r) == [("Arjun Rao", "send_for_review")]
    change(a, main, cap, "4,000,000", "3,000,000")
    r = row(users, cap)
    assert r["client"]["state"] == "confirmed", r
    change(a, main, cap, "3,000,000", "4,000,000")
    r = row(users, cap)
    assert r["client"]["state"] == "reopened", r


def test_5_a_clause_that_is_not_in_the_official_copy(env, users, priya):
    p, main = priya(), main_of(env)
    a = users["arjun"]
    side = mkbranch(a, env, "side")
    insert(a, side, "A clause only the side copy has.", "b_side_new")
    answer(p, ask(users, side, "b_side_new"), "yes")
    r = row(users, "b_side_new")
    assert (r["wording"], r["branch_id"], r["client"]["state"]) == (None, main, "not_in_official")

    cap = bid_of(a, main, SELLER)
    answer(p, ask(users, main, cap), "yes")
    approve_clause(users, main, cap)
    delete(a, main, cap)
    r = row(users, cap)
    assert r["wording"] is None and states(r) == ("reopened", "reopened"), r
    assert acts(r) == [("Arjun Rao", "ask_again"), ("Maya Sen", "approve")]


def test_5_a_new_question_replaces_the_state_but_keeps_the_confirmed_wording(env, users, priya):
    p, main = priya(), main_of(env)
    a = users["arjun"]
    cap = bid_of(a, main, SELLER)
    yes_words = words(a, main, cap)
    answer(p, ask(users, main, cap), "yes")
    change(a, main, cap, "3,000,000", "4,000,000")
    second = ask(users, main, cap, "And now?", who="maya")
    r = row(users, cap)
    assert (r["client"]["state"], r["client"]["question_id"], r["client"]["confirmed_wording"]) == ("waiting", second, yes_words)
    answer(p, second, "no")
    r = row(users, cap)
    assert (r["client"]["state"], r["client"]["confirmed_wording"]) == ("declined", yes_words)
    assert acts(r) == [("Maya Sen", "reply")]
    answer(p, ask(users, main, cap, "Sure?"), "yes")
    r = row(users, cap)
    assert (r["client"]["state"], r["client"]["confirmed_wording"]) == ("confirmed", words(a, main, cap))


def test_4_a_direct_edit_is_not_an_approval(env, users):
    main = main_of(env)
    cap = bid_of(users["maya"], main, SELLER)
    for who, old, new in (("maya", "3,000,000", "4,000,000"), ("arjun", "4,000,000", "5,000,000")):
        change(users[who], main, cap, old, new)
        assert pulse(users["maya"])["rows"] == []


def test_4_who_may_approve_a_clause(env, users, priya):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    cap, date = bid_of(a, main, SELLER), bid_of(a, main, DATE)
    approve_clause(users, main, date)                                   # the route works
    wording = words(a, main, cap)
    for u, codes in ((a, (403,)), (users["nisha"], (403,)), (users["kabir"], (403,)), (users["leena"], (404,)), (p, REFUSED)):
        r = u.post(approve_url(main, cap), {"wording": wording})
        assert r.status_code in codes, r.text
    side = mkbranch(a, env, "side")
    r = m.post(approve_url(side, cap), {"wording": wording})
    assert r.status_code == 400, r.text
    change(a, main, cap, "3,000,000", "4,000,000")
    r = m.post(approve_url(main, cap), {"wording": wording})
    assert r.status_code == 409, r.text
    r = m.post(approve_url(main, "b_none"), {"wording": wording})
    assert r.status_code in (404, 409), r.text
    assert [x["block_id"] for x in pulse(m)["rows"]] == [date]


def test_4_5_only_the_latest_approval_counts(env, users):
    main = main_of(env)
    a, m = users["arjun"], users["maya"]
    cap = bid_of(a, main, SELLER)
    first = words(a, main, cap)
    approve_clause(users, main, cap)
    r = row(users, cap)
    assert states(r) == ("not_asked", "approved")
    assert (r["client"]["question_id"], r["client"]["confirmed_wording"]) == (None, None)
    assert (r["partner"]["by"], r["partner"]["approved_wording"], r["wording"]) == ("Maya Sen", first, first)
    assert r["next"] == []

    change(m, main, cap, "3,000,000", "4,000,000")                      # even the partner's own edit is not an approval
    r = row(users, cap)
    assert states(r) == ("not_asked", "reopened") and r["partner"]["approved_wording"] == first
    assert r["next"] == [{"who_id": m.id, "who": "Maya Sen", "action": "approve"}]
    assert pulse(a)["counts"]["reopened"] == 1

    approve_clause(users, main, cap)
    r = row(users, cap)
    assert r["partner"]["state"] == "approved" and r["partner"]["approved_wording"] == words(a, main, cap) != first
    change(a, main, cap, "4,000,000", "3,000,000")
    r = row(users, cap)
    assert r["partner"]["state"] == "reopened", "an earlier approval does not count any more"


def test_4_an_applied_review_approves_the_clauses_it_changed(env, users):
    main = main_of(env)
    a, m = users["arjun"], users["maya"]
    cap, conf = bid_of(a, main, SELLER), bid_of(a, main, CONF)
    side = mkbranch(a, env, "side")
    change(users["nisha"], main, conf, "three years", "four years")     # direct edit after the copy was made, not part of the review
    change(a, side, cap, "3,000,000", "4,000,000")
    insert(a, side, NOTICE_30, "b_notice")
    apply_review(env, users, side, merged_by="arjun")
    assert sorted(x["block_id"] for x in pulse(m)["rows"]) == sorted([cap, "b_notice"])
    for blk in (cap, "b_notice"):
        r = row(users, blk)
        assert states(r) == ("not_asked", "approved") and r["next"] == []
        assert (r["partner"]["by"], r["partner"]["approved_wording"]) == ("Maya Sen", words(a, main, blk)), "the approver, not who applied it"
        assert r["partner"]["at"]


def test_4_nothing_is_approved_before_the_review_is_applied_or_on_another_copy(env, users):
    main = main_of(env)
    a, m = users["arjun"], users["maya"]
    cap = bid_of(a, main, SELLER)
    side = mkbranch(a, env, "side")
    change(a, side, cap, "3,000,000", "4,000,000")
    target = mkbranch(a, env, "another-target")
    apply_review(env, users, side, target=target)
    assert pulse(m)["rows"] == [], "applied to a personal copy, not to the official one"
    apply_review(env, users, side, stop_before_merge=True)
    assert pulse(m)["rows"] == [], "approved but not applied"


@pytest.mark.parametrize("choice", ["ours", "theirs"])
def test_4_a_clause_in_conflict_is_approved_whichever_wording_is_kept(env, users, choice):
    main = main_of(env)
    a = users["arjun"]
    cap = bid_of(a, main, SELLER)
    side = mkbranch(a, env, "side")
    change(a, side, cap, "3,000,000", "4,000,000")
    change(users["nisha"], main, cap, "3,000,000", "5,000,000")
    apply_review(env, users, side, resolve=choice)
    kept = CAP5 if choice == "ours" else CAP4
    r = row(users, cap)
    assert r["partner"]["state"] == "approved" and kept in r["partner"]["approved_wording"], r


def test_4_moving_a_clause_in_a_review_does_not_approve_it(env, users):
    main = main_of(env)
    a = users["arjun"]
    cap, date, foot = (bid_of(a, main, s) for s in (SELLER, DATE, FOOTER))
    side = mkbranch(a, env, "side")
    post_op(a, side, moves=[{"block_id": cap, "after_id": foot}])
    change(a, side, date, "15 June 2027", "1 July 2027")
    apply_review(env, users, side)
    assert [x["block_id"] for x in pulse(users["maya"])["rows"]] == [date]


def test_5_a_difference_from_an_instruction(env, users, priya):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    cap = bid_of(a, main, SELLER)
    ins = add_instruction(users, "The liability cap should be INR 4,000,000.")
    add_instruction(users, "The agreement takes effect on 15 June 2027.")   # matches: not a reason for a row
    r = row(users, cap)
    assert states(r) == ("not_asked", "not_approved")
    [d] = r["differs"]
    assert (d["instruction_id"], d["status"], d["kind"], d["asked"]) == (ins, "differs", "liability_cap", CAP4)
    assert cap in [f["block_id"] for f in d["found"]]
    assert r["next"] == [{"who_id": None, "who": "Legal team", "action": "fix_or_ask"}]
    got = pulse(m)
    assert [x["block_id"] for x in got["rows"]] == [cap] and got["counts"]["differs"] == 1

    approve_clause(users, main, cap)
    r = row(users, cap)
    assert r["partner"]["state"] == "approved" and len(r["differs"]) == 1
    assert r["next"] == [{"who_id": None, "who": "Legal team", "action": "fix_or_ask"}]

    ask(users, main, cap)
    r = row(users, cap)
    assert len(r["differs"]) == 1 and acts(r) == [(PRIYA, "answer")], "someone already asked the client"

    change(a, main, cap, "3,000,000", "4,000,000")
    r = row(users, cap)
    assert r["differs"] == [] and pulse(m)["counts"]["differs"] == 0


def test_5_counts_over_several_clauses(env, users, priya):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    cap, date, conf, foot = (bid_of(a, main, s) for s in (SELLER, DATE, CONF, FOOTER))
    ask(users, main, conf)                                              # waiting
    answer(p, ask(users, main, date), "yes")                            # confirmed
    approve_clause(users, main, foot)
    change(a, main, foot, "pending", "still pending")                   # reopened (partner)
    add_instruction(users, "The liability cap should be INR 4,000,000.")   # differs
    got = pulse(m)
    assert sorted(x["block_id"] for x in got["rows"]) == sorted([cap, date, conf, foot])
    assert got["counts"] == {"waiting_client": 1, "confirmed": 1, "reopened": 1, "differs": 1}


# ============================================================================================== 6. a yes updates the instruction
def test_6_a_yes_updates_the_recorded_instruction(env, users, priya):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    cap = bid_of(a, main, SELLER)
    text = "The liability cap should be INR 4,000,000."
    ins = add_instruction(users, text)
    before = check_item(m, main, ins, "liability_cap")
    assert before["status"] == "differs" and not before.get("updated_by_client")
    assert context_item(m, ins)["client_updates"] == []

    qid = ask(users, main, cap)
    answer(p, qid, "yes")
    for u in (m, a):
        item = check_item(u, main, ins, "liability_cap")
        assert "3,000,000" in item["asked"] and item["status"] == "matches", item
        upd = item["updated_by_client"]
        assert set(upd) == {"at", "question_id", "was"}
        assert (upd["question_id"], upd["was"]) == (qid, CAP4) and upd["at"]
    ctx = context_item(m, ins)
    assert ctx["text"] == text, "the original instruction is kept"
    [u1] = ctx["client_updates"]
    assert set(u1) == {"kind", "value", "at"} and u1["kind"] == "liability_cap" and "3,000,000" in u1["value"]
    r = row(users, cap)
    assert r["differs"] == [] and pulse(m)["counts"]["differs"] == 0
    for other in ok(m.get(f"/api/cases/{A}"))["context"]:
        if other["id"] != ins:
            assert other["client_updates"] == []


def test_6_the_status_is_worked_out_against_the_new_value(env, users, priya):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    cap = bid_of(a, main, SELLER)
    ins = add_instruction(users, "The liability cap must be INR 3,000,000.")
    assert check_item(m, main, ins, "liability_cap")["status"] == "matches"
    side = mkbranch(a, env, "side")
    change(a, side, cap, "3,000,000", "5,000,000")
    answer(p, ask(users, side, cap), "yes")
    item = check_item(m, main, ins, "liability_cap")
    assert "5,000,000" in item["asked"] and item["status"] == "differs"
    assert item["updated_by_client"]["was"] == CAP3
    assert check_item(m, side, ins, "liability_cap")["status"] == "matches"
    [d] = row(users, cap)["differs"]
    assert d["instruction_id"] == ins and "5,000,000" in d["asked"]


def test_6_an_instruction_with_two_kinds_keeps_the_other(env, users, priya):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    ins = add_instruction(users, "The liability cap must be INR 4,000,000. Use a notice period of 30 days.")
    notice_before = check_item(m, main, ins, "notice_period")
    answer(p, ask(users, main, bid_of(a, main, SELLER)), "yes")
    cap_item, notice = check_item(m, main, ins, "liability_cap"), check_item(m, main, ins, "notice_period")
    assert "3,000,000" in cap_item["asked"] and cap_item["updated_by_client"]
    assert not notice.get("updated_by_client")
    assert (notice["asked"], notice["status"]) == (notice_before["asked"], notice_before["status"])
    assert [u["kind"] for u in context_item(m, ins)["client_updates"]] == ["liability_cap"]


@pytest.mark.parametrize("instruction,kind,clause,was,now", [
    ("The agreement takes effect on 1 July 2027.", "effective_date", DATE, "1 July 2027", "15 June 2027"),
    ("Use a notice period of 45 days.", "notice_period", NOTICE_30, "45 days", "30 days"),
])
def test_6_dates_and_notice_periods_are_updated_too(env, users, priya, instruction, kind, clause, was, now):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    insert(a, main, NOTICE_30, "b_notice")
    cap_ins = add_instruction(users, "The liability cap should be INR 4,000,000.")
    ins = add_instruction(users, instruction)
    assert check_item(m, main, ins, kind)["status"] == "differs"
    answer(p, ask(users, main, bid_of(a, main, clause)), "yes")
    item = check_item(m, main, ins, kind)
    assert (item["asked"], item["status"], item["updated_by_client"]["was"]) == (now, "matches", was), item
    assert [u["kind"] for u in context_item(m, ins)["client_updates"]] == [kind]
    other = check_item(m, main, cap_ins, "liability_cap")
    assert other["asked"] == CAP4 and not other.get("updated_by_client")


@pytest.mark.parametrize("ans,note", [("no", ""), ("clarify", "What does this mean?")])
def test_6_no_and_clarify_change_nothing(env, users, priya, ans, note):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    ins = add_instruction(users, "The liability cap should be INR 4,000,000.")
    before = check_items(m, main, ins)
    answer(p, ask(users, main, bid_of(a, main, SELLER)), ans, note)
    after = check_items(m, main, ins)
    assert [{**i, "updated_by_client": None} for i in after] == [{**i, "updated_by_client": None} for i in before]
    assert not any(i.get("updated_by_client") for i in after)
    assert context_item(m, ins)["client_updates"] == []


def test_6_an_instruction_that_already_asked_for_that_value_is_not_marked(env, users, priya):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    ins = add_instruction(users, "The liability cap must be INR 30 lakh.")
    answer(p, ask(users, main, bid_of(a, main, SELLER)), "yes")
    item = check_item(m, main, ins, "liability_cap")
    assert (item["asked"], item["status"]) == ("INR 30 lakh", "matches") and not item.get("updated_by_client")
    assert context_item(m, ins)["client_updates"] == []


def test_6_editing_the_instruction_ends_the_clients_update(env, users, priya):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    ins = add_instruction(users, "The liability cap should be INR 4,000,000.")
    answer(p, ask(users, main, bid_of(a, main, SELLER)), "yes")
    assert check_item(m, main, ins, "liability_cap")["updated_by_client"]
    tick()
    text = "The liability cap should be INR 6,000,000."
    ok(m.put(f"/api/context/{ins}", {"text": text, "source": "call"}))
    item = check_item(m, main, ins, "liability_cap")
    assert (item["asked"], item["status"]) == ("INR 6,000,000", "differs") and not item.get("updated_by_client")
    ctx = context_item(m, ins)
    assert (ctx["text"], ctx["client_updates"]) == (text, [])


def test_6_instructions_without_an_update_have_an_empty_list(env, users):
    context = ok(users["maya"].get(f"/api/cases/{A}"))["context"]
    assert len(context) == 2
    assert [c.get("client_updates") for c in context] == [[], []]


# ============================================================================================== 7. history, privacy
def test_7_the_clause_story_tells_the_firm_who_asked_and_what_was_answered(env, users, priya):
    p, main = priya(), main_of(env)
    a = users["arjun"]
    cap = bid_of(a, main, SELLER)
    answer(p, ask(users, main, cap, "Is this right?"), "clarify", "In total?")
    answer(p, ask(users, main, cap, "In total, yes?", who="maya"), "yes")
    for who in ("maya", "arjun", "nisha"):
        got = [e for e in story_entries(users[who], main, cap) if e["kind"].startswith("client_")]
        assert [(e["kind"], e["by"], e["reason"]) for e in got] == [
            ("client_asked", "Arjun Rao", ["Is this right?"]),
            ("client_answered", PRIYA, ["clarify", "In total?"]),
            ("client_asked", "Maya Sen", ["In total, yes?"]),
            ("client_answered", PRIYA, ["yes"]),
        ], who
        assert all(e["at"] for e in got)
    assert "imported" in [e["kind"] for e in story_entries(a, main, cap)]
    r = users["kabir"].get(f"/api/branches/{main}/blocks/{cap}/story")
    assert r.status_code == 200, r.text
    assert [e["kind"] for e in r.json()["entries"]] == ["imported"]
    assert "Is this right?" not in r.text and "In total" not in r.text


def test_7_the_invited_reviewer_sees_nothing_of_it(env, users, priya):
    p, main = priya(), main_of(env)
    a, m, k = users["arjun"], users["maya"], users["kabir"]
    cap, date = bid_of(a, main, SELLER), bid_of(a, main, DATE)
    qid = ask(users, main, cap, "KABIRMUSTNOTSEE question?")
    answer(p, qid, "clarify", "KABIRMUSTNOTSEE note")
    approve_clause(users, main, date)
    change(a, main, date, "15 June 2027", "1 July 2027")
    assert len(pulse(m)["rows"]) == 2

    overview = ok(k.get(f"/api/cases/{A}"))
    assert not [x for x in overview["activity"] if x["action"].startswith(("client.", "clause."))]
    assert not [x for x in overview["for_you"] if x["kind"] == "clause"]
    for url in (f"/api/cases/{A}", f"/api/branches/{main}", f"/api/branches/{main}/blocks/{cap}/story",
                f"/api/branches/{main}/blocks/{date}/story", f"/api/branches/{main}/history",
                f"/api/branches/{main}/instruction-check", f"/api/search?q=KABIRMUSTNOTSEE&case_id={A}", "/api/client/questions"):
        r = k.get(url)
        assert r.status_code == 200, (url, r.text)
        for hidden in ("KABIRMUSTNOTSEE note", "KABIRMUSTNOTSEE question", PRIYA, "client_asked", "client_answered", "client.", "clause.approve"):
            assert hidden not in r.text, (url, hidden)
    assert questions(k) == []
    for r in (k.get(f"/api/cases/{A}/pulse"), k.get(f"/api/cases/{A}/clients")):
        assert r.status_code == 403 and "KABIR" not in r.text, r.text


def test_7_audit_entries_without_any_text(env, users, priya, conn):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    cap = bid_of(a, main, SELLER)
    change(a, main, cap, "shall not exceed", "AUDITWORDING shall not exceed")
    qid = ask(users, main, cap, "AUDITQUESTION?")
    answer(p, qid, "clarify", "AUDITNOTE")
    approve_clause(users, main, cap)

    logged = [dict(r) for r in conn.execute("SELECT * FROM audit_log")]
    assert {"client.ask", "client.answer", "clause.approve"} <= {r["action"] for r in logged}
    blob = json.dumps(logged)
    for text in ("AUDITWORDING", "AUDITQUESTION", "AUDITNOTE", "aggregate liability"):
        assert text not in blob
    seen = {x["action"] for x in ok(m.get(f"/api/cases/{A}"))["activity"]}
    assert {"client.ask", "client.answer", "clause.approve"} <= seen
    theirs = ok(users["kabir"].get(f"/api/cases/{A}"))["activity"]
    assert not {"client.ask", "client.answer", "clause.approve"} & {x["action"] for x in theirs}


def test_7_question_wording_and_note_are_encrypted_on_disk(env, users, priya):
    p, main = priya(), main_of(env)
    a = users["arjun"]
    cap = bid_of(a, main, SELLER)
    change(a, main, cap, "shall not exceed", "ZQXWORDING7731 shall not exceed")
    qid = ask(users, main, cap, "ZQXQUESTION7731?")
    answer(p, qid, "clarify", "ZQXNOTE7731")
    approve_clause(users, main, cap)
    r = row(users, cap)
    assert "ZQXWORDING7731" in r["partner"]["approved_wording"] and r["client"]["note"] == "ZQXNOTE7731"

    raw = b"".join(f.read_bytes() for f in env.tmp.glob("workspace.db*") if not f.name.endswith("-shm"))
    assert b"Sahyadri acquisition" in raw, "control: unencrypted names are readable"
    for marker in ("ZQXWORDING7731", "ZQXQUESTION7731", "ZQXNOTE7731"):
        for encoding in ("utf-8", "utf-16-le"):
            assert marker.encode(encoding) not in raw, marker


def test_7_an_existing_database_is_upgraded_without_losing_anything(env, users, conn):
    assert hasattr(seedmod, "add_demo_client"), "app.seed.add_demo_client is missing"
    main = main_of(env)
    cap = bid_of(users["arjun"], main, SELLER)
    change(users["arjun"], main, cap, "3,000,000", "4,000,000")         # work that must survive

    # turn the database back into one from before the feature
    conn.execute("PRAGMA foreign_keys=OFF")
    new = tables(conn) - OLD_TABLES
    assert new, "no new tables"
    for r in conn.execute("SELECT type, name FROM sqlite_master WHERE type IN ('trigger','view')").fetchall():
        if r["name"] not in ("revisions_no_update", "revisions_no_delete"):
            conn.execute(f'DROP {r["type"]} "{r["name"]}"')
    for t in new:
        conn.execute(f'DROP TABLE IF EXISTS "{t}"')
    client = conn.execute("SELECT id, firm_id FROM users WHERE username='priya'").fetchone()
    assert client, "the normal seed does not create priya"
    conn.execute("DELETE FROM sessions WHERE user_id=?", (client["id"],))
    conn.execute("DELETE FROM users WHERE id=?", (client["id"],))
    conn.execute("DELETE FROM firms WHERE id=?", (client["firm_id"],))
    conn.execute("PRAGMA foreign_keys=ON")

    old = dump(conn, OLD_TABLES)
    db.upgrade(conn)
    db.upgrade(conn)
    assert new <= tables(conn), f"upgrade.sql does not create {new - tables(conn)}"
    assert dump(conn, OLD_TABLES) == old

    seedmod.add_demo_client(conn)
    once = dump(conn, tables(conn))
    seedmod.add_demo_client(conn)
    assert dump(conn, tables(conn)) == once, "calling it twice is harmless"
    for t in OLD_TABLES - {"users", "firms"}:
        assert once[t] == old[t], t
    for t in ("users", "firms"):
        assert set(old[t]) <= set(once[t]) and len(once[t]) == len(old[t]) + 1, t

    p = sign_in_priya(env)
    assert questions(p) == []
    answer(p, ask(users, main, cap), "yes")
    assert row(users, cap)["client"]["state"] == "confirmed"
    assert CAP4 in words(users["arjun"], main, cap)


# ============================================================================================== 8. for you
def _expect_item(u, env, blk):
    [item] = clause_items(u)
    assert set(item) == {"kind", "branch_id", "block_id", "by", "text", "ts", "comment_id", "review_id"}, item
    assert (item["branch_id"], item["block_id"], item["comment_id"], item["review_id"]) == (main_of(env), blk, None, None)
    assert item["by"] in (PRIYA, "Maya Sen", "Arjun Rao", "Nisha Verma", "Sahyadri acquisition agreement"), item
    assert isinstance(item["text"], str) and item["text"].strip() and len(item["text"]) <= 200
    assert item["ts"]
    return item


def test_8_a_partner_is_told_about_a_confirmed_clause_until_it_is_approved(env, users, priya):
    p, main = priya(), main_of(env)
    a, m = users["arjun"], users["maya"]
    cap = bid_of(a, main, SELLER)
    qid = ask(users, main, cap)
    assert all(clause_items(u) == [] for u in (m, a, users["nisha"])), "waiting for the client, not for the firm"
    answer(p, qid, "yes")
    _expect_item(m, env, cap)
    assert clause_items(a) == [] and clause_items(users["nisha"]) == [] and clause_items(users["kabir"]) == []
    approve_clause(users, main, cap)
    assert clause_items(m) == []
    change(a, main, cap, "3,000,000", "4,000,000")
    _expect_item(m, env, cap)                                           # partner: approve
    _expect_item(a, env, cap)                                           # asker: ask again
    assert clause_items(users["nisha"]) == []


def test_8_the_person_who_asked_is_told_about_replies_and_unsent_wording(env, users, priya):
    p, main = priya(), main_of(env)
    a, m, n = users["arjun"], users["maya"], users["nisha"]
    cap, date = bid_of(a, main, SELLER), bid_of(a, main, DATE)
    answer(p, ask(users, main, cap, who="nisha"), "no")
    _expect_item(n, env, cap)
    assert clause_items(a) == [] and clause_items(m) == []

    side = mkbranch(a, env, "side")
    change(a, side, date, "15 June 2027", "1 July 2027")
    answer(p, ask(users, side, date, who="arjun"), "yes")
    _expect_item(a, env, date)                                          # send for review
    _expect_item(n, env, cap)
    assert clause_items(m) == []


def test_8_a_difference_for_the_legal_team_names_no_one(env, users):
    main = main_of(env)
    cap = bid_of(users["arjun"], main, SELLER)
    add_instruction(users, "The liability cap should be INR 4,000,000.")
    assert row(users, cap)["next"][0]["who_id"] is None
    for u in users.values():
        r = u.get(f"/api/cases/{A}")
        if r.status_code == 200:
            assert [i for i in r.json()["for_you"] if i["kind"] == "clause"] == []
