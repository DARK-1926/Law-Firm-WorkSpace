"""Firm-only comments: written from the SPEC, before the feature exists.

An invited reviewer (kabir) must never receive an internal comment or review comment, nor its text, quoted words
or id. Bodies and quoted words below are unique sentinels, so a plain substring search of a whole response is
enough to prove a leak. Only the public API is used, apart from the upgrade tests, which build a database in the
shape it had BEFORE this feature (frozen copy of that schema below).
"""
import io
import json
import sqlite3
import time
import uuid
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import crypto
from app.blocks import plain
from app.main import app
from conftest import A
from helpers import block, edit, head, mkbranch

SELLER, PROTECT = "The Seller", "Each party shall protect"
SAMPLE = Path(__file__).resolve().parents[2] / "sample_data" / "sources"


# ---------------------------------------------------------------------------------------------- helpers
def main_branch(env):
    return env.ids["agreement_doc"][1]


def comment(u, bid, block_id, body, internal=None, **extra):
    """internal=None means the field is left out of the request."""
    payload = {"block_id": block_id, "body": body, **extra}
    if internal is not None:
        payload["internal"] = internal
    r = u.post(f"/api/branches/{bid}/comments", payload)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def review_comment(u, rid, body, internal=None, kind="comment"):
    payload = {"body": body, "kind": kind}
    if internal is not None:
        payload["internal"] = internal
    r = u.post(f"/api/reviews/{rid}/comments", payload)
    assert r.status_code == 200, r.text


def listed(u, bid):
    """body -> comment, as this user sees the draft."""
    return {c["body"]: c for c in head(u, bid)["comments"]}


def detail(u, rid):
    r = u.get(f"/api/reviews/{rid}")
    assert r.status_code == 200, r.text
    return r.json()


def activity(u):
    r = u.get(f"/api/cases/{A}")
    assert r.status_code == 200, r.text
    return r.json()["activity"]


def assert_hidden(text, *secrets):
    leaked = [s for s in secrets if s in text]
    assert not leaked, f"the invited reviewer received {leaked}"


def bodies(entries):
    return {c["body"] for c in entries}


def pair(users, bid, block_id, tag, **extra):
    """One internal and one shared firm comment on the same paragraph."""
    secret, shared = f"SECRET-{tag}", f"OPEN-{tag}"
    sid = comment(users["arjun"], bid, block_id, secret, internal=True, **extra)
    oid = comment(users["arjun"], bid, block_id, shared, internal=False, **extra)
    return secret, sid, shared, oid


def simple_review(env, users, name="side"):
    source = mkbranch(users["arjun"], env, name)
    r = users["arjun"].post("/api/reviews", {"source_branch_id": source, "target_branch_id": main_branch(env), "title": name})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def drafts(env, users, tag="d"):
    """Two drafts that clash on the liability clause; the source also changes the confidentiality clause cleanly."""
    target = mkbranch(users["arjun"], env, f"{tag}-target")
    source = mkbranch(users["nisha"], env, f"{tag}-source")
    for who, bid, amount in (("arjun", target, "4,000,000"), ("nisha", source, "5,000,000")):
        c = block(users[who], bid, SELLER)
        edit(users[who], bid, c["id"], c["markup"].replace("3,000,000", amount))
    p = block(users["nisha"], source, PROTECT)
    edit(users["nisha"], source, p["id"], p["markup"] + " Draft notes are covered too.")
    return target, source, block(users["nisha"], source, SELLER)["id"], p["id"]


def open_review(users, target, source, title="Liability"):
    r = users["arjun"].post("/api/reviews", {"source_branch_id": source, "target_branch_id": target, "title": title})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    assert users["arjun"].post(f"/api/reviews/{rid}/submit").status_code == 200
    return rid


def make_preview(users, rid, resolve=True):
    pv = users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": {}})
    assert pv.status_code == 200, pv.text
    if not resolve:
        return pv.json()
    res = {c["block_id"]: {"choice": "theirs", "reason": "client instruction"} for c in pv.json()["conflicts"]}
    pv = users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": res})
    assert pv.status_code == 200, pv.text
    return pv.json()


def approve_and_merge(users, rid, preview_id):
    r = users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": preview_id})
    assert r.status_code == 200, r.text
    r = users["arjun"].post(f"/api/reviews/{rid}/merge")
    assert r.status_code == 200, r.text


def conflict_of(d, block_id):
    return next(c for c in d["preview"]["conflicts"] if c["block_id"] == block_id)


def change_of(d, block_id):
    return next(c for c in d["preview"]["changes"] if c["block_id"] == block_id)


def docx_text(response):
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as z:
        return "".join(z.read(n).decode("utf8", "replace") for n in z.namelist())


def vanished_quote(users, bid, marker, body, internal):
    """Comment on words that are then removed from the draft, so only the saved quote still holds them."""
    u = users["arjun"]
    b = block(u, bid, PROTECT)
    before = b["markup"]
    edit(u, bid, b["id"], f"{before} {marker}")
    start = plain(f"{before} {marker}").index(marker)
    cid = comment(u, bid, b["id"], body, internal=internal, start=start, end=start + len(marker), quote=marker)
    edit(u, bid, b["id"], before)
    return cid


# ---------------------------------------------------------------------------------------------- the flag (rules 1-4)
@pytest.mark.parametrize("who", ["maya", "arjun"])
def test_firm_branch_comment_is_internal_when_left_out(env, users, who):
    bid = main_branch(env)
    comment(users[who], bid, block(users[who], bid, SELLER)["id"], "no flag sent")
    assert listed(users["maya"], bid)["no flag sent"].get("internal") is True


@pytest.mark.parametrize("who", ["maya", "arjun"])
@pytest.mark.parametrize("flag", [True, False])
def test_firm_branch_comment_keeps_the_flag_sent(env, users, who, flag):
    bid = main_branch(env)
    comment(users[who], bid, block(users[who], bid, SELLER)["id"], "flag sent", internal=flag)
    assert listed(users["nisha"], bid)["flag sent"].get("internal") is flag


@pytest.mark.parametrize("who,kind", [("maya", "comment"), ("arjun", "comment"), ("maya", "changes")])
@pytest.mark.parametrize("flag,expected", [(None, True), (True, True), (False, False)])
def test_firm_review_comment_flag(env, users, who, kind, flag, expected):
    rid = simple_review(env, users)
    review_comment(users[who], rid, "firm note", internal=flag, kind=kind)
    [c] = detail(users["maya"], rid)["comments"]
    assert c["body"] == "firm note" and c.get("internal") is expected


@pytest.mark.parametrize("flag", [None, True, False])
def test_reviewer_branch_comment_is_always_shared(env, users, flag):
    bid = main_branch(env)
    comment(users["kabir"], bid, block(users["kabir"], bid, SELLER)["id"], "from outside", internal=flag)
    assert listed(users["maya"], bid)["from outside"].get("internal") is False
    assert "from outside" in listed(users["kabir"], bid)


@pytest.mark.parametrize("flag,kind", [(None, "comment"), (True, "comment"), (True, "changes")])
def test_reviewer_review_comment_is_always_shared(env, users, flag, kind):
    rid = simple_review(env, users)
    review_comment(users["kabir"], rid, "from outside", internal=flag, kind=kind)
    [c] = detail(users["maya"], rid)["comments"]
    assert c.get("internal") is False
    assert bodies(detail(users["kabir"], rid)["comments"]) == {"from outside"}


def test_open_comments_returned_to_firm_carry_the_flag(env, users):
    target, source, cap, prot = drafts(env, users)
    secret_c, _, open_c, _ = pair(users, source, cap, "conflict")
    secret_p, _, open_p, _ = pair(users, source, prot, "clean")
    rid = open_review(users, target, source)
    pv = make_preview(users, rid, resolve=False)
    d = detail(users["maya"], rid)
    for entries in (conflict_of(d, cap)["open_comments"], change_of(d, prot)["open_comments"],
                    next(c for c in pv["conflicts"] if c["block_id"] == cap)["open_comments"]):
        flags = {c["body"]: c.get("internal") for c in entries}
        assert sorted(flags.values(), key=str) == [False, True], flags
        assert all(flags[b] is b.startswith("SECRET") for b in flags), flags


# ---------------------------------------------------------------------------------------------- leak paths (rule 5)
def test_reviewer_comment_list_hides_internal_on_every_draft(env, users):
    bid = main_branch(env)
    other = mkbranch(users["arjun"], env, "other-draft")
    cap = block(users["arjun"], bid, SELLER)["id"]
    secret, sid, shared, oid = pair(users, bid, cap, "list")
    default_id = comment(users["maya"], other, cap, "SECRET-default")
    for draft in (bid, other):
        assert {secret, shared, "SECRET-default"} <= set(listed(users["nisha"], draft))       # firm sees all
        r = users["kabir"].get(f"/api/branches/{draft}")
        assert bodies(r.json()["comments"]) == {shared}
        assert_hidden(r.text, secret, sid, "SECRET-default", default_id)
        assert_hidden(users["kabir"].get(f"/api/cases/{A}").text, secret, sid, "SECRET-default", default_id)


def test_reviewer_never_gets_internal_quoted_words(env, users):
    bid = main_branch(env)
    sid = vanished_quote(users, bid, "VANISHEDSECRETWORDS", "SECRET-quote", True)
    vanished_quote(users, bid, "VANISHEDOPENWORDS", "OPEN-quote", False)
    assert listed(users["maya"], bid)["SECRET-quote"]["quote"] == "VANISHEDSECRETWORDS"
    r = users["kabir"].get(f"/api/branches/{bid}")
    assert [c["quote"] for c in r.json()["comments"]] == ["VANISHEDOPENWORDS"]
    assert_hidden(r.text, "VANISHEDSECRETWORDS", "SECRET-quote", sid)


def test_reference_check_hides_internal_comments(env, users):
    bid = main_branch(env)
    fid = env.ids["01_acquisition_agreement_v1.docx"]["file_id"]
    sid = vanished_quote(users, bid, "VANISHEDSECRETWORDS", "SECRET-ref", True)
    oid = vanished_quote(users, bid, "VANISHEDOPENWORDS", "OPEN-ref", False)
    data = (SAMPLE / "07_acquisition_agreement_v2.docx").read_bytes()
    r = users["arjun"].post(f"/api/files/{fid}/versions", files={"file": ("07_acquisition_agreement_v2.docx", data)})
    assert r.status_code == 200, r.text
    firm = users["maya"].get(f"/api/files/{fid}/reference-check").json()["comments"]
    assert {c["comment_id"] for c in firm} == {sid, oid}
    r = users["kabir"].get(f"/api/files/{fid}/reference-check")
    assert r.status_code == 200
    assert [c["comment_id"] for c in r.json()["comments"]] == [oid]
    assert_hidden(r.text, sid, "VANISHEDSECRETWORDS", "SECRET-ref")


def test_review_detail_hides_internal_review_comments(env, users):
    rid = simple_review(env, users)
    review_comment(users["arjun"], rid, "SECRET-rc-default")
    review_comment(users["maya"], rid, "SECRET-rc-explicit", internal=True)
    review_comment(users["maya"], rid, "SECRET-rc-changes", internal=True, kind="changes")
    review_comment(users["maya"], rid, "OPEN-rc", internal=False)
    review_comment(users["kabir"], rid, "OPEN-guest")
    assert len(detail(users["arjun"], rid)["comments"]) == 5
    r = users["kabir"].get(f"/api/reviews/{rid}")
    assert bodies(r.json()["comments"]) == {"OPEN-rc", "OPEN-guest"}
    assert_hidden(r.text, "SECRET-rc-default", "SECRET-rc-explicit", "SECRET-rc-changes")


def test_preview_conflicts_hide_internal_open_comments(env, users):
    target, source, cap, _ = drafts(env, users)
    secret, sid, shared, oid = pair(users, source, cap, "conflict")
    rid = open_review(users, target, source)
    make_preview(users, rid, resolve=False)                       # prepared by the firm, then read by the reviewer
    assert bodies(conflict_of(detail(users["maya"], rid), cap)["open_comments"]) == {secret, shared}
    r = users["kabir"].get(f"/api/reviews/{rid}")
    assert [c["id"] for c in conflict_of(r.json(), cap)["open_comments"]] == [oid]
    assert_hidden(r.text, secret, sid)


def test_preview_changes_hide_internal_open_comments(env, users):
    target, source, _, prot = drafts(env, users)
    secret, sid, shared, oid = pair(users, source, prot, "clean")
    rid = open_review(users, target, source)
    make_preview(users, rid, resolve=False)
    assert bodies(change_of(detail(users["maya"], rid), prot)["open_comments"]) == {secret, shared}
    r = users["kabir"].get(f"/api/reviews/{rid}")
    assert [c["id"] for c in change_of(r.json(), prot)["open_comments"]] == [oid]
    assert_hidden(r.text, secret, sid)


def test_preview_resolutions_do_not_list_internal_ids(env, users):
    target, source, cap, _ = drafts(env, users)
    secret, sid, shared, oid = pair(users, source, cap, "resolution")
    rid = open_review(users, target, source)
    make_preview(users, rid)
    assert set(detail(users["maya"], rid)["preview"]["resolutions"][cap]["open_comments"]) == {sid, oid}
    r = users["kabir"].get(f"/api/reviews/{rid}")
    assert sid not in r.json()["preview"]["resolutions"][cap].get("open_comments", [])
    assert_hidden(r.text, sid, secret)


def test_merged_review_decisions_hide_internal_open_comments(env, users):
    target, source, cap, _ = drafts(env, users)
    secret, sid, shared, oid = pair(users, source, cap, "decision")
    rid = open_review(users, target, source)
    approve_and_merge(users, rid, make_preview(users, rid)["id"])
    firm = detail(users["maya"], rid)["decisions"][0]["open_comments"]
    assert bodies(firm) == {secret, shared}
    r = users["kabir"].get(f"/api/reviews/{rid}")
    assert [c["id"] for c in r.json()["decisions"][0]["open_comments"]] == [oid]
    assert_hidden(r.text, secret, sid)


def test_merge_activity_entry_does_not_carry_internal_ids(env, users):
    target, source, cap, _ = drafts(env, users)
    secret, sid, _, _ = pair(users, source, cap, "merge-activity")
    rid = open_review(users, target, source)
    approve_and_merge(users, rid, make_preview(users, rid)["id"])
    assert sid in json.dumps(activity(users["maya"]))                       # the firm's record is unchanged
    assert_hidden(users["kabir"].get(f"/api/cases/{A}").text, sid, secret)


def test_activity_has_no_entry_for_internal_comment_events(env, users):
    bid = main_branch(env)
    cap = block(users["arjun"], bid, SELLER)["id"]
    before, firm_before = activity(users["kabir"]), len(activity(users["maya"]))
    cid = comment(users["arjun"], bid, cap, "SECRET-activity")
    assert activity(users["kabir"]) == before, "adding an internal comment showed up"
    assert users["maya"].post(f"/api/comments/{cid}/resolved").status_code == 200
    assert activity(users["kabir"]) == before, "resolving an internal comment showed up"
    assert users["arjun"].post(f"/api/comments/{cid}/open").status_code == 200
    assert activity(users["kabir"]) == before, "reopening an internal comment showed up"
    assert len(activity(users["maya"])) == firm_before + 3


@pytest.mark.parametrize("who,kind", [("arjun", "comment"), ("maya", "changes")])
def test_activity_has_no_entry_for_internal_review_comments(env, users, who, kind):
    rid = simple_review(env, users)
    before, firm_before = activity(users["kabir"]), len(activity(users["maya"]))
    review_comment(users[who], rid, "SECRET-rc-activity", kind=kind)
    assert activity(users["kabir"]) == before
    assert len(activity(users["maya"])) == firm_before + 1


def test_activity_still_shows_events_on_shared_comments(env, users):
    bid = main_branch(env)
    cap = block(users["arjun"], bid, SELLER)["id"]
    rid = simple_review(env, users)
    before = len(activity(users["kabir"]))
    cid = comment(users["arjun"], bid, cap, "OPEN-activity", internal=False)
    assert users["maya"].post(f"/api/comments/{cid}/resolved").status_code == 200
    review_comment(users["maya"], rid, "OPEN-rc-activity", internal=False)
    assert len(activity(users["kabir"])) == before + 3


def test_search_does_not_reveal_internal_comments(env, users):
    bid = main_branch(env)
    sid = vanished_quote(users, bid, "VANISHEDSECRETWORDS", "SECRET-search", True)
    for q in ("SECRET-search", "VANISHEDSECRETWORDS", sid):
        r = users["kabir"].get("/api/search", params={"q": q})
        assert r.status_code == 200 and r.json() == [], r.text


def test_exports_do_not_contain_internal_comments(env, users):
    target, source, cap, _ = drafts(env, users)
    secret, sid, _, _ = pair(users, source, cap, "export")
    qid = vanished_quote(users, source, "VANISHEDSECRETWORDS", "SECRET-export-quote", True)
    rid = open_review(users, target, source)
    review_comment(users["arjun"], rid, "SECRET-export-rc")
    approve_and_merge(users, rid, make_preview(users, rid)["id"])
    for url in (f"/api/branches/{source}/export", f"/api/branches/{target}/export", f"/api/reviews/{rid}/export"):
        assert_hidden(docx_text(users["kabir"].get(url)), secret, sid, qid, "VANISHEDSECRETWORDS", "SECRET-export-quote", "SECRET-export-rc")


# ---------------------------------------------------------------------------------------------- live connection
class Sock:
    def __init__(self, client, user, bid):
        self.ws = client.websocket_connect("/ws").__enter__()
        self.ws.send_text(json.dumps({"type": "auth", "token": user.h["Authorization"][7:]}))
        assert json.loads(self.ws.receive_text())["type"] == "auth_ok"
        self.ws.send_text(json.dumps({"type": "subscribe", "branch_id": bid}))
        self.drain()

    def drain(self, settle=0.6):
        """Everything received so far. Ends on a ping answer, so it never waits for a message that may not come."""
        time.sleep(settle)
        mark = uuid.uuid4().hex
        self.ws.send_text(json.dumps({"type": "ping", "t": mark}))
        got = []
        while True:
            raw = self.ws.receive_text()
            m = json.loads(raw)
            if m["type"] == "pong" and m.get("t") == mark:
                return got
            got.append(raw)

    def close(self):
        self.ws.__exit__(None, None, None)


def test_websocket_sends_the_reviewer_nothing_for_internal_comments(env, users):
    bid = main_branch(env)
    other = mkbranch(users["arjun"], env, "live-other")
    cap = block(users["arjun"], bid, SELLER)["id"]
    rid = simple_review(env, users, "live-review")
    with TestClient(app) as rt:                                   # startup gives the hub its event loop
        socks = [Sock(rt, users["kabir"], bid), Sock(rt, users["kabir"], other)]

        def shared_comment_arrives(body):                         # control: the sockets really are being pushed to
            comment(users["arjun"], bid, cap, body, internal=False)
            for s in socks:
                assert any(json.loads(m)["type"] == "update" for m in s.drain()), "no push for a shared comment"

        try:
            shared_comment_arrives("OPEN-live-first")
            sid = comment(users["arjun"], bid, cap, "SECRET-live", start=0, end=10)
            assert users["maya"].post(f"/api/comments/{sid}/resolved").status_code == 200
            assert users["maya"].post(f"/api/comments/{sid}/open").status_code == 200
            review_comment(users["arjun"], rid, "SECRET-live-rc")
            for s in socks:
                got = s.drain(1.0)
                assert got == [], f"a message was sent for an internal comment: {[json.loads(m)['type'] for m in got]}"
            # here the draft itself is edited, so pushes are right: they must still not carry comment data
            quoted = vanished_quote(users, bid, "VANISHEDSECRETWORDS", "SECRET-live-quote", True)
            for s in socks:
                assert_hidden("".join(s.drain()), "SECRET-live", sid, quoted)
            shared_comment_arrives("OPEN-live-last")
        finally:
            for s in socks:
                s.close()


# ---------------------------------------------------------------------------------------------- resolve / reopen (rules 6, 7)
def test_reviewer_cannot_resolve_or_reopen_an_internal_comment(env, users):
    bid = main_branch(env)
    cap = block(users["arjun"], bid, SELLER)["id"]
    cid = comment(users["arjun"], bid, cap, "SECRET-state")
    missing = users["kabir"].post("/api/comments/cm_does_not_exist/resolved")
    assert missing.status_code == 404
    for state, current in (("resolved", "open"), ("open", "open"), ("open", "resolved"), ("resolved", "resolved")):
        if listed(users["maya"], bid)["SECRET-state"]["state"] != current:
            assert users["maya"].post(f"/api/comments/{cid}/{current}").status_code == 200
        firm_log = activity(users["maya"])
        r = users["kabir"].post(f"/api/comments/{cid}/{state}")
        assert r.status_code == 404 and r.json() == missing.json(), (state, current, r.status_code, r.text)
        assert listed(users["maya"], bid)["SECRET-state"]["state"] == current
        assert activity(users["maya"]) == firm_log


def test_shared_comments_still_work_for_everyone(env, users):
    bid = main_branch(env)
    cap = block(users["arjun"], bid, SELLER)["id"]
    firm_id = comment(users["arjun"], bid, cap, "OPEN-firm", internal=False)
    guest_id = comment(users["kabir"], bid, cap, "OPEN-guest")
    for who in ("maya", "arjun", "nisha", "kabir"):
        assert set(listed(users[who], bid)) == {"OPEN-firm", "OPEN-guest"}
    for who, cid, body in (("kabir", firm_id, "OPEN-firm"), ("arjun", guest_id, "OPEN-guest"), ("kabir", guest_id, "OPEN-guest")):
        for state in ("resolved", "open"):
            assert users[who].post(f"/api/comments/{cid}/{state}").status_code == 200
            assert listed(users["kabir"], bid)[body]["state"] == state


def test_member_moved_to_invited_reviewer_loses_internal_comments(env, users):
    bid = main_branch(env)
    cap = block(users["arjun"], bid, SELLER)["id"]
    secret, sid, shared, _ = pair(users, bid, cap, "demoted")
    own = comment(users["nisha"], bid, cap, "SECRET-own-before")
    rid = simple_review(env, users)
    review_comment(users["nisha"], rid, "SECRET-own-rc")
    r = users["maya"].patch(f"/api/cases/{A}/members/{users['nisha'].id}", {"role": "invited_reviewer"})
    assert r.status_code == 200, r.text
    for url in (f"/api/branches/{bid}", f"/api/reviews/{rid}", f"/api/cases/{A}"):
        assert_hidden(users["nisha"].get(url).text, secret, sid, "SECRET-own-before", own, "SECRET-own-rc")
    assert set(listed(users["nisha"], bid)) == {shared}
    assert users["nisha"].post(f"/api/comments/{sid}/resolved").status_code == 404
    comment(users["nisha"], bid, cap, "OPEN-after-move", internal=True)
    assert listed(users["maya"], bid)["OPEN-after-move"].get("internal") is False


# ---------------------------------------------------------------------------------------------- another firm (rule 9)
def test_other_firm_gets_404_for_everything(env, users):
    bid = main_branch(env)
    cap = block(users["arjun"], bid, SELLER)["id"]
    _, sid, _, oid = pair(users, bid, cap, "firm-b")
    rid = simple_review(env, users)
    leena, fid = users["leena"], env.ids["01_acquisition_agreement_v1.docx"]["file_id"]
    for url in (f"/api/branches/{bid}", f"/api/branches/{bid}/export", f"/api/reviews/{rid}", f"/api/reviews/{rid}/export",
                f"/api/cases/{A}", f"/api/files/{fid}/reference-check"):
        assert leena.get(url).status_code == 404, url
    for flag in (True, False):
        assert leena.post(f"/api/branches/{bid}/comments", {"block_id": cap, "body": "x", "internal": flag}).status_code == 404
        assert leena.post(f"/api/reviews/{rid}/comments", {"body": "x", "internal": flag}).status_code == 404
    for cid in (sid, oid):
        for state in ("resolved", "open"):
            assert leena.post(f"/api/comments/{cid}/{state}").status_code == 404
    assert leena.get("/api/search", params={"q": "SECRET-firm-b"}).json() == []


# ---------------------------------------------------------------------------------------------- upgrading (rule 8)
# schema.sql + tasks.sql exactly as they were before this feature. Do not update this to match newer schemas.
OLD_SCHEMA = """
CREATE TABLE firms(id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE clients(id TEXT PRIMARY KEY, firm_id TEXT NOT NULL REFERENCES firms(id), name TEXT NOT NULL);
CREATE TABLE cases(id TEXT PRIMARY KEY, firm_id TEXT NOT NULL REFERENCES firms(id),
  client_id TEXT NOT NULL REFERENCES clients(id), name TEXT NOT NULL, code TEXT NOT NULL);
CREATE TABLE users(id TEXT PRIMARY KEY, firm_id TEXT NOT NULL REFERENCES firms(id), username TEXT UNIQUE NOT NULL,
  name TEXT NOT NULL, email TEXT NOT NULL, password_hash TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE sessions(token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
  expires_at REAL NOT NULL, revoked_at REAL);
CREATE TABLE memberships(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL REFERENCES users(id),
  case_id TEXT NOT NULL REFERENCES cases(id), role TEXT NOT NULL CHECK(role IN('partner','editor','invited_reviewer')),
  granted_at REAL NOT NULL, revoked_at REAL, permission_version INTEGER NOT NULL DEFAULT 1,
  UNIQUE(user_id, case_id));
CREATE TABLE invitations(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), email TEXT NOT NULL,
  role TEXT NOT NULL, token_hash TEXT UNIQUE NOT NULL, expires_at REAL NOT NULL, used_at REAL,
  created_by TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE login_attempts(username TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE case_keys(case_id TEXT PRIMARY KEY REFERENCES cases(id), wrapped_key BLOB NOT NULL);
CREATE TABLE folders(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), parent_id TEXT REFERENCES folders(id),
  name TEXT NOT NULL, deleted_at REAL);
CREATE TABLE files(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), folder_id TEXT REFERENCES folders(id),
  name TEXT NOT NULL, source_key TEXT, review_source INTEGER NOT NULL DEFAULT 0, archived_at REAL);
CREATE TABLE file_versions(id TEXT PRIMARY KEY, file_id TEXT NOT NULL REFERENCES files(id), version_no INTEGER NOT NULL,
  replaces_version_id TEXT, sha256 TEXT NOT NULL, size INTEGER NOT NULL, blob_name TEXT NOT NULL, mime TEXT NOT NULL,
  original_name TEXT NOT NULL, uploaded_by TEXT NOT NULL, uploaded_at REAL NOT NULL, extracted_enc BLOB NOT NULL,
  UNIQUE(file_id, version_no));
CREATE TABLE documents(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), file_id TEXT REFERENCES files(id),
  title TEXT NOT NULL, source_version_id TEXT, created_by TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE branches(id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id), name TEXT NOT NULL,
  created_from_revision_id TEXT, created_by TEXT NOT NULL, created_at REAL NOT NULL, head_revision_id TEXT,
  UNIQUE(document_id, name));
CREATE TABLE revisions(id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id),
  branch_id TEXT NOT NULL REFERENCES branches(id), parent_ids TEXT NOT NULL, seq INTEGER NOT NULL,
  author_id TEXT NOT NULL, note TEXT NOT NULL, kind TEXT NOT NULL, blocks_enc BLOB NOT NULL,
  content_hash TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TRIGGER revisions_no_update BEFORE UPDATE ON revisions BEGIN SELECT RAISE(ABORT,'revisions are immutable'); END;
CREATE TRIGGER revisions_no_delete BEFORE DELETE ON revisions BEGIN SELECT RAISE(ABORT,'revisions are immutable'); END;
CREATE TABLE edit_conflicts(id TEXT PRIMARY KEY, document_id TEXT NOT NULL, branch_id TEXT NOT NULL, block_id TEXT NOT NULL,
  base_enc BLOB, current_enc BLOB, incoming_enc BLOB, author_id TEXT NOT NULL, kind TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', created_at REAL NOT NULL, resolved_by TEXT, resolved_revision_id TEXT);
CREATE TABLE idempotency_keys(user_id TEXT NOT NULL, key TEXT NOT NULL, action TEXT NOT NULL, result_json TEXT NOT NULL,
  created_at REAL NOT NULL, PRIMARY KEY(user_id, key));
CREATE TABLE comments(id TEXT PRIMARY KEY, case_id TEXT NOT NULL, document_id TEXT NOT NULL, branch_id TEXT NOT NULL,
  revision_id TEXT NOT NULL, block_id TEXT NOT NULL, quote TEXT NOT NULL, start INTEGER, "end" INTEGER,
  author_id TEXT NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'open', created_at REAL NOT NULL);
CREATE TABLE comment_events(id INTEGER PRIMARY KEY AUTOINCREMENT, comment_id TEXT NOT NULL, actor_id TEXT NOT NULL,
  event TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE findings(id TEXT PRIMARY KEY, case_id TEXT NOT NULL, source_version_id TEXT NOT NULL, block_index INTEGER NOT NULL,
  start INTEGER NOT NULL, "end" INTEGER NOT NULL, kind TEXT NOT NULL, raw_value TEXT, norm_value TEXT, label TEXT NOT NULL,
  sentence TEXT NOT NULL);
CREATE TABLE finding_corrections(id TEXT PRIMARY KEY, case_id TEXT NOT NULL, kind TEXT NOT NULL, value TEXT NOT NULL,
  note TEXT NOT NULL, author_id TEXT NOT NULL, created_at REAL NOT NULL, partner_confirmed_by TEXT, confirmed_at REAL);
CREATE TABLE review_requests(id TEXT PRIMARY KEY, case_id TEXT NOT NULL, document_id TEXT NOT NULL,
  source_branch_id TEXT NOT NULL, target_branch_id TEXT NOT NULL, title TEXT NOT NULL, state TEXT NOT NULL,
  created_by TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE review_comments(id INTEGER PRIMARY KEY AUTOINCREMENT, review_id TEXT NOT NULL, author_id TEXT NOT NULL,
  kind TEXT NOT NULL, body TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE merge_previews(id TEXT PRIMARY KEY, review_id TEXT NOT NULL, base_rev TEXT NOT NULL, ours_rev TEXT NOT NULL,
  theirs_rev TEXT NOT NULL, merged_enc BLOB NOT NULL, merged_hash TEXT NOT NULL, conflicts_enc BLOB NOT NULL,
  resolutions_enc BLOB NOT NULL, warnings TEXT NOT NULL, created_by TEXT NOT NULL, created_at REAL NOT NULL, superseded_at REAL);
CREATE TABLE approvals(id TEXT PRIMARY KEY, review_id TEXT NOT NULL, preview_id TEXT NOT NULL, approver_id TEXT NOT NULL,
  target_rev TEXT NOT NULL, source_rev TEXT NOT NULL, base_rev TEXT NOT NULL, merged_hash TEXT NOT NULL, created_at REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'valid', reason TEXT);
CREATE UNIQUE INDEX approvals_one_live ON approvals(review_id, preview_id, approver_id) WHERE status='valid';
CREATE TABLE merges(id TEXT PRIMARY KEY, review_id TEXT NOT NULL UNIQUE, revision_id TEXT NOT NULL, approval_id TEXT NOT NULL,
  base_rev TEXT NOT NULL, target_rev TEXT NOT NULL, source_rev TEXT NOT NULL, merged_by TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE case_context(id TEXT PRIMARY KEY, case_id TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1, created_by TEXT NOT NULL, deleted_at REAL);
CREATE TABLE case_ai_services(case_id TEXT NOT NULL, provider TEXT NOT NULL, allowed INTEGER NOT NULL, PRIMARY KEY(case_id, provider));
CREATE TABLE ai_requests(id TEXT PRIMARY KEY, case_id TEXT NOT NULL, document_id TEXT NOT NULL, branch_id TEXT NOT NULL,
  user_id TEXT NOT NULL, input_revision_id TEXT NOT NULL, block_id TEXT NOT NULL, sel_start INTEGER NOT NULL, sel_end INTEGER NOT NULL,
  sel_hash TEXT NOT NULL, sel_text_enc BLOB NOT NULL, instruction TEXT NOT NULL, context_json TEXT NOT NULL, provider TEXT NOT NULL,
  demo_mode TEXT, state TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 1, generation_token TEXT NOT NULL, outcome TEXT,
  progress INTEGER NOT NULL DEFAULT 0, message TEXT, feedback TEXT, parent_request_id TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE ai_proposals(id TEXT PRIMARY KEY, request_id TEXT NOT NULL, attempt INTEGER NOT NULL, reply_id TEXT NOT NULL UNIQUE,
  text_enc BLOB NOT NULL, state TEXT NOT NULL DEFAULT 'pending', accepted_revision_id TEXT, undo_revision_id TEXT,
  old_text_enc BLOB, created_at REAL NOT NULL);
CREATE TABLE ai_pending_replies(id TEXT PRIMARY KEY, request_id TEXT NOT NULL, attempt INTEGER NOT NULL,
  generation_token TEXT NOT NULL, reply_id TEXT NOT NULL, kind TEXT NOT NULL, text_enc BLOB, held INTEGER NOT NULL DEFAULT 1,
  delivered_at REAL);
CREATE TABLE ai_events(id INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL, ts REAL NOT NULL, event TEXT NOT NULL);
CREATE TABLE audit_log(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, actor_id TEXT, case_id TEXT, action TEXT NOT NULL,
  target_type TEXT, target_id TEXT, revision_id TEXT, detail TEXT);
CREATE INDEX idx_rev_branch ON revisions(branch_id, seq);
CREATE INDEX idx_audit_case ON audit_log(case_id, id);
CREATE TABLE tasks(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id),
  title_enc BLOB NOT NULL, assignee_id TEXT NOT NULL REFERENCES users(id), due_date TEXT,
  branch_id TEXT REFERENCES branches(id), created_by TEXT NOT NULL, created_at REAL NOT NULL,
  done_at REAL, done_by TEXT);
CREATE INDEX tasks_by_case ON tasks(case_id);
"""


def old_copy(current: Path, old: Path):
    """A database of the old shape holding the same rows as the current one (columns the old one had)."""
    db = sqlite3.connect(old, isolation_level=None)
    db.executescript(OLD_SCHEMA)
    db.execute("ATTACH DATABASE ? AS cur", (str(current),))
    tables = [r[0] for r in db.execute("SELECT name FROM main.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    db.execute("BEGIN")
    for t in tables:
        cols = ",".join(f'"{r[1]}"' for r in db.execute(f"PRAGMA main.table_info({t})"))
        db.execute(f"INSERT INTO main.{t}({cols}) SELECT {cols} FROM cur.{t}")
    db.execute("COMMIT")
    db.execute("DETACH DATABASE cur")
    db.row_factory = sqlite3.Row
    return db


def start_server():
    with TestClient(app):
        pass


# (key, author, state): everything here was written before there was any "internal" flag
LEGACY = [("arjun", "arjun", "open"), ("maya", "maya", "resolved"), ("nisha", "nisha", "open"),
          ("kabir", "kabir", "open"), ("gone", "leena", "open")]
LEGACY_SHARED = {"kabir", "gone"}                    # the authors who were invited reviewers on THIS case
LEGACY_REVIEW = [("arjun", "comment"), ("maya", "changes"), ("kabir", "comment"), ("kabir", "changes")]


@pytest.fixture
def legacy(env, users, tmp_path, monkeypatch):
    # 1. reviews, previews and a merge, with no comments yet
    target, source, cap, _ = drafts(env, users, "merged")
    merged = open_review(users, target, source, "Merged before upgrade")
    approve_and_merge(users, merged, make_preview(users, merged)["id"])
    target2, source2, cap2, _ = drafts(env, users, "waiting")
    waiting = open_review(users, target2, source2, "Waiting at upgrade")
    make_preview(users, waiting)
    heads = {b: head(users["arjun"], b)["revision_id"] for b in (source, source2)}
    doc = env.ids["agreement_doc"][0]

    # 2. the same data in the old shape, then comments written the way the old version wrote them
    old_path = tmp_path / "before-feature.db"
    db = old_copy(env.tmp / "workspace.db", old_path)
    now = time.time()
    uid = {r["username"]: r["id"] for r in db.execute("SELECT id, username FROM users")}
    # leena once reviewed this case from outside and has since been removed
    db.execute("INSERT INTO memberships(user_id,case_id,role,granted_at,revoked_at) VALUES(?,?,?,?,?)",
               (uid["leena"], A, "invited_reviewer", now - 100, now - 10))
    # nisha is a reviewer on a DIFFERENT case, but an editor on this one
    db.execute("INSERT INTO memberships(user_id,case_id,role,granted_at) VALUES(?,?,?,?)",
               (uid["nisha"], "A-RESTRICTED-002", "invited_reviewer", now))

    def log(actor, action, target_type, target_id, revision=None):
        db.execute("INSERT INTO audit_log(ts,actor_id,case_id,action,target_type,target_id,revision_id,detail) VALUES(?,?,?,?,?,?,?,?)",
                   (now, uid[actor], A, action, target_type, target_id, revision, "{}"))

    made = {}
    for where, (bid, block_id, rid) in {"m": (source, cap, merged), "w": (source2, cap2, waiting)}.items():
        for key, author, state in LEGACY:
            cid = f"cm_legacy_{where}_{key}"
            body, quote = f"LEGACY-{where}-{key}-body", f"LEGACY{where}{key}QUOTE"
            db.execute('INSERT INTO comments(id,case_id,document_id,branch_id,revision_id,block_id,quote,start,"end",author_id,body,state,created_at) '
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (cid, A, doc, bid, heads[bid], block_id, quote, 0, len(quote), uid[author], body, state, now))
            log(author, "comment.add", "comment", cid, heads[bid])
            if state == "resolved":
                db.execute("INSERT INTO comment_events(comment_id,actor_id,event,ts) VALUES(?,?,?,?)", (cid, uid[author], "resolved", now))
                log(author, "comment.resolved", "comment", cid)
            made[where, key] = {"id": cid, "body": body, "quote": quote, "state": state, "author": author}
        # a firm member acting on the reviewer's comment: an event on a SHARED comment
        for event in ("resolved", "open"):
            db.execute("INSERT INTO comment_events(comment_id,actor_id,event,ts) VALUES(?,?,?,?)",
                       (f"cm_legacy_{where}_kabir", uid["arjun"], event, now))
            log("arjun", "comment." + event, "comment", f"cm_legacy_{where}_kabir")
        for author, kind in LEGACY_REVIEW:
            db.execute("INSERT INTO review_comments(review_id,author_id,kind,body,ts) VALUES(?,?,?,?,?)",
                       (rid, uid[author], kind, f"LEGACYRC-{where}-{author}-{kind}", now))
            log(author, "review." + kind, "review", rid)

        # what the old version stored inside each preview: the open comments, text and all
        stored = [{"id": made[where, k]["id"], "author": made[where, k]["author"], "body": made[where, k]["body"],
                   "quote": made[where, k]["quote"], "branch": "source"} for k, _, s in LEGACY if s == "open"]
        ids = [c["id"] for c in stored]
        for p in db.execute("SELECT id, conflicts_enc, resolutions_enc FROM merge_previews WHERE review_id=?", (rid,)).fetchall():
            conflicts = crypto.unseal_json(db, A, p["conflicts_enc"])
            resolutions = crypto.unseal_json(db, A, p["resolutions_enc"])
            for c in conflicts:
                c["open_comments"] = stored if c["block_id"] == block_id else []
            for k, v in resolutions.items():
                v["open_comments"] = ids if k == block_id else []
            db.execute("UPDATE merge_previews SET conflicts_enc=?, resolutions_enc=? WHERE id=?",
                       (crypto.seal_json(db, A, conflicts), crypto.seal_json(db, A, resolutions), p["id"]))
    row = db.execute("SELECT id, detail FROM audit_log WHERE action='review.merge' AND target_id=?", (merged,)).fetchone()
    merge_detail = json.loads(row["detail"])
    for x in merge_detail["resolved_conflicts"]:
        x["open_comments"] = [made["m", k]["id"] for k, _, s in LEGACY if s == "open"]
    db.execute("UPDATE audit_log SET detail=? WHERE id=?", (json.dumps(merge_detail, sort_keys=True), row["id"]))
    db.close()

    # 3. the server now runs against that old database
    monkeypatch.setenv("APP_DB_PATH", str(old_path))
    start_server()
    return type("Legacy", (), {"made": made, "merged": merged, "waiting": waiting, "drafts": {"m": source, "w": source2},
                               "blocks": {"m": cap, "w": cap2}})


def firm_secrets(legacy):
    out = []
    for (where, key), c in legacy.made.items():
        if key not in LEGACY_SHARED:
            out += [c["id"], c["body"], c["quote"]]
    for where in ("m", "w"):
        out += [f"LEGACYRC-{where}-{a}-{k}" for a, k in LEGACY_REVIEW if a != "kabir"]
    return out


def flags(u, legacy):
    """Every comment and review comment the firm sees -> its flag."""
    out = {}
    for bid in legacy.drafts.values():
        out.update({c["body"]: c.get("internal") for c in head(u, bid)["comments"]})
    for rid in (legacy.merged, legacy.waiting):
        out.update({c["body"]: c.get("internal") for c in detail(u, rid)["comments"]})
    return out


def test_upgrade_keeps_all_data(users, legacy):
    seen = {c["id"]: c for c in head(users["maya"], legacy.drafts["m"])["comments"]}
    assert len(seen) == len(legacy.made)
    for c in legacy.made.values():
        assert (seen[c["id"]]["body"], seen[c["id"]]["quote"], seen[c["id"]]["state"]) == (c["body"], c["quote"], c["state"])
    for where, rid in (("m", legacy.merged), ("w", legacy.waiting)):
        assert bodies(detail(users["maya"], rid)["comments"]) == {f"LEGACYRC-{where}-{a}-{k}" for a, k in LEGACY_REVIEW}
    open_ids = {legacy.made["m", k]["id"] for k, _, s in LEGACY if s == "open"}
    assert {c["id"] for c in detail(users["maya"], legacy.merged)["decisions"][0]["open_comments"]} == open_ids


def test_upgrade_marks_each_comment_by_its_authors_role(users, legacy):
    seen = flags(users["maya"], legacy)
    for (where, key), c in legacy.made.items():
        assert seen[c["body"]] is (key not in LEGACY_SHARED), (c["body"], seen[c["body"]])
    for where in ("m", "w"):
        for author, kind in LEGACY_REVIEW:
            body = f"LEGACYRC-{where}-{author}-{kind}"
            assert seen[body] is (author != "kabir"), (body, seen[body])


def test_upgrade_old_stored_open_comments_carry_the_flag_for_firm(users, legacy):
    for entries in (detail(users["maya"], legacy.merged)["decisions"][0]["open_comments"],
                    conflict_of(detail(users["maya"], legacy.waiting), legacy.blocks["w"])["open_comments"]):
        for c in entries:
            assert c.get("internal") is (not c["id"].endswith(("kabir", "gone"))), c


def test_upgrade_reviewer_comment_list_hides_old_firm_comments(users, legacy):
    for where, bid in legacy.drafts.items():
        r = users["kabir"].get(f"/api/branches/{bid}")
        assert bodies(r.json()["comments"]) == {c["body"] for (_, k), c in legacy.made.items() if k in LEGACY_SHARED}
        assert_hidden(r.text, *firm_secrets(legacy))


def test_upgrade_reviewer_merged_review_hides_old_firm_comments(users, legacy):
    r = users["kabir"].get(f"/api/reviews/{legacy.merged}")
    assert r.status_code == 200, r.text
    assert bodies(r.json()["comments"]) == {"LEGACYRC-m-kabir-comment", "LEGACYRC-m-kabir-changes"}
    assert {c["id"] for c in r.json()["decisions"][0]["open_comments"]} == {"cm_legacy_m_kabir", "cm_legacy_m_gone"}
    assert_hidden(r.text, *firm_secrets(legacy))


def test_upgrade_reviewer_waiting_review_hides_old_firm_comments(users, legacy):
    r = users["kabir"].get(f"/api/reviews/{legacy.waiting}")
    assert r.status_code == 200, r.text
    assert bodies(r.json()["comments"]) == {"LEGACYRC-w-kabir-comment", "LEGACYRC-w-kabir-changes"}
    entries = conflict_of(r.json(), legacy.blocks["w"])["open_comments"]
    assert {c["id"] for c in entries} == {"cm_legacy_w_kabir", "cm_legacy_w_gone"}
    assert_hidden(r.text, *firm_secrets(legacy))


def test_upgrade_reviewer_activity_hides_old_firm_events(users, legacy):
    r = users["kabir"].get(f"/api/cases/{A}")
    seen = r.json()["activity"]
    kabir = "Kabir Das"
    on_comments = [(a["action"], a["actor"]) for a in seen if a["target"] == "comment"]
    # per draft set: kabir's add, the removed reviewer's add, and arjun resolving + reopening kabir's (shared) comment
    assert sorted(a for a, who in on_comments if who == "Arjun Rao") == ["comment.open"] * 2 + ["comment.resolved"] * 2, on_comments
    assert sorted(a for a, who in on_comments if who != "Arjun Rao") == ["comment.add"] * 4, on_comments
    on_reviews = [(a["action"], a["actor"]) for a in seen if a["action"] in ("review.comment", "review.changes")]
    assert sorted(on_reviews) == sorted([("review.comment", kabir), ("review.changes", kabir)] * 2)
    assert_hidden(r.text, *[c["id"] for (_, k), c in legacy.made.items() if k not in LEGACY_SHARED])


def test_upgrade_reviewer_cannot_change_old_firm_comments(users, legacy):
    for key in ("arjun", "maya", "nisha"):
        for state in ("resolved", "open"):
            assert users["kabir"].post(f"/api/comments/cm_legacy_m_{key}/{state}").status_code == 404
    assert users["kabir"].post("/api/comments/cm_legacy_m_gone/resolved").status_code == 200
    after = {c["id"]: c["state"] for c in head(users["maya"], legacy.drafts["m"])["comments"]}
    assert after["cm_legacy_m_arjun"] == "open" and after["cm_legacy_m_maya"] == "resolved"


def test_upgrade_a_second_start_changes_nothing(users, legacy):
    bid, cap = legacy.drafts["w"], legacy.blocks["w"]
    comment(users["arjun"], bid, cap, "AFTER-firm-shared", internal=False)
    comment(users["arjun"], bid, cap, "AFTER-firm-default")
    review_comment(users["arjun"], legacy.waiting, "AFTER-rc-shared", internal=False)
    review_comment(users["arjun"], legacy.waiting, "AFTER-rc-default")
    # a later role change must not make a start re-decide what was already written
    r = users["maya"].patch(f"/api/cases/{A}/members/{users['nisha'].id}", {"role": "invited_reviewer"})
    assert r.status_code == 200, r.text
    first = flags(users["maya"], legacy)
    assert first["AFTER-firm-shared"] is False and first["AFTER-rc-shared"] is False
    assert first["AFTER-firm-default"] is True and first["AFTER-rc-default"] is True
    assert first["LEGACY-w-nisha-body"] is True
    start_server()
    start_server()
    assert flags(users["maya"], legacy) == first


def test_restarting_a_new_database_keeps_every_flag(env, users):
    bid = main_branch(env)
    cap = block(users["arjun"], bid, SELLER)["id"]
    rid = simple_review(env, users)
    for body, flag in (("OPEN-restart", False), ("SECRET-restart", True)):
        comment(users["arjun"], bid, cap, body, internal=flag)
        review_comment(users["arjun"], rid, "rc-" + body, internal=flag)
    start_server()
    start_server()
    assert {b: c.get("internal") for b, c in listed(users["maya"], bid).items()} == {"OPEN-restart": False, "SECRET-restart": True}
    assert {c["body"]: c.get("internal") for c in detail(users["maya"], rid)["comments"]} == {"rc-OPEN-restart": False, "rc-SECRET-restart": True}
    assert_hidden(users["kabir"].get(f"/api/branches/{bid}").text, "SECRET-restart")
