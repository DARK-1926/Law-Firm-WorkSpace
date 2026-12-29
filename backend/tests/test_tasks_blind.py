"""Black-box tests for "tasks and case home", written from the SPEC only (not from the implementation).

Run with --tb=line. The seed may already hold tasks, so tests look tasks up by the id they created.
"""
import io
import json
import logging
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import clock, crypto, db, files as F
from app.main import app
from conftest import A, B_, PW, R_, Who
from helpers import mkbranch
from live import BACKEND, free_port

LEENA_MAIL = "leena@iyermenon.example"


@pytest.fixture
def users(env):
    c = TestClient(app, raise_server_exceptions=False)     # a server crash shows up as a 500, not a traceback
    return {n: Who(c, n) for n in ("maya", "arjun", "nisha", "kabir", "leena")}


# ---------------------------------------------------------------- helpers
def case(u, cid=A):
    r = u.get(f"/api/cases/{cid}")
    assert r.status_code == 200, f"GET case {cid}: {r.status_code} {r.text[:200]}"
    return r.json()


def tasks(u, cid=A):
    return case(u, cid)["tasks"]


def by_id(u, tid, cid=A):
    found = [t for t in tasks(u, cid) if t["id"] == tid]
    assert len(found) == 1, f"task {tid} listed {len(found)} times"
    return found[0]


def post(u, assignee, title="Check the schedule", cid=A, **extra):
    return u.post(f"/api/cases/{cid}/tasks", {"title": title, "assignee_id": getattr(assignee, "id", assignee), **extra})


def make(u, assignee, title="Check the schedule", cid=A, **extra):
    r = post(u, assignee, title, cid, **extra)
    assert r.status_code == 200, f"create task: {r.status_code} {r.text[:200]}"
    return r.json()["id"]


def patch(u, tid, **body):
    return u.patch(f"/api/tasks/{tid}", body)


def remove(users, who, cid=A):
    r = users["maya"].delete(f"/api/cases/{cid}/members/{users[who].id}")
    assert r.status_code == 200, r.text


def set_role(users, who, role):
    r = users["maya"].patch(f"/api/cases/{A}/members/{users[who].id}", {"role": role})
    assert r.status_code == 200, r.text


def invite_leena(users):
    tok = users["maya"].post(f"/api/cases/{A}/invitations", {"email": LEENA_MAIL, "role": "invited_reviewer"}).json()["token"]
    assert users["leena"].post("/api/invitations/accept", {"token": tok}).status_code == 200


def restricted_doc(conn, users):
    """A real draft in the second firm-A case (the seed only has drafts in case A)."""
    from docx import Document
    d, buf = Document(), io.BytesIO()
    d.add_paragraph("Restricted dispute memo.")
    d.save(buf)
    fid, _, _ = F.upload_file(conn, users["maya"].id, R_, None, "restricted-memo.docx", buf.getvalue())
    did, bid, _ = F.import_as_document(conn, users["maya"].id, fid)
    return did, bid


def poll(fn, want, timeout=3.0):
    end = time.time() + timeout
    while True:
        got = fn()
        if got == want or time.time() > end:
            return got
        time.sleep(0.05)


# ---------------------------------------------------------------- shape and ordering
def test_case_home_task_shape(env, users):
    did, main, _ = env.ids["agreement_doc"]
    side = mkbranch(users["arjun"], env, "side-draft")
    plain_id = make(users["maya"], users["nisha"], "No date, no draft")
    full_id = make(users["arjun"], users["kabir"], "Dated with draft", due_date="2027-01-15", branch_id=side)
    body = case(users["maya"])
    assert isinstance(body["working_now"], list) and body["working_now"] == []
    keys = {"id", "title", "assignee_id", "assignee", "assignee_active", "due_date", "branch_id", "branch", "document", "done"}
    p, f = by_id(users["maya"], plain_id), by_id(users["maya"], full_id)
    assert keys <= set(p) and keys <= set(f), sorted(set(p))
    assert (p["title"], p["assignee_id"], p["assignee"]) == ("No date, no draft", users["nisha"].id, "Nisha Verma")
    assert p["assignee_active"] is True and p["done"] is False
    assert p["due_date"] is None and p["branch_id"] is None and not p["branch"] and not p["document"]
    assert (f["due_date"], f["branch_id"], f["branch"]) == ("2027-01-15", side, "side-draft")
    assert f["document"] == _rows("SELECT title FROM documents WHERE id=?", did)[0]["title"]


def _rows(sql, *args):
    c = db.connect()
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def test_tasks_ordered_by_due_date_undated_last_also_after_patch(env, users):
    m = users["maya"]
    u1 = make(m, users["arjun"], "undated first")
    d3 = make(m, users["arjun"], "far future", due_date="9999-12-31")
    d1 = make(m, users["arjun"], "this year", due_date="2026-12-31")
    d2 = make(m, users["arjun"], "january", due_date="2027-02-01")
    u2 = make(m, users["arjun"], "undated second")
    assert patch(m, d1, done=True).status_code == 200          # done tasks are still ordered by date

    def check(expected_dated):
        got = tasks(m)
        dates = [t["due_date"] for t in got]
        assert dates == sorted([d for d in dates if d]) + [None] * dates.count(None), dates
        assert [t["id"] for t in got if t["id"] in expected_dated] == expected_dated

    check([d1, d2, d3])
    assert patch(m, d3, due_date="2026-01-01").status_code == 200
    assert patch(m, d1, due_date="").status_code == 200
    assert patch(m, u1, due_date="2028-01-01").status_code == 200
    check([d3, d2, u1])
    assert [t["id"] for t in tasks(m)].index(u2) > [t["id"] for t in tasks(m)].index(u1)


def test_tasks_of_another_case_are_not_listed(env, users):
    a = make(users["maya"], users["arjun"], "for case A")
    r = make(users["maya"], users["arjun"], "for restricted case", cid=R_)
    assert r not in [t["id"] for t in tasks(users["maya"])]
    assert a not in [t["id"] for t in tasks(users["maya"], R_)]
    assert r in [t["id"] for t in tasks(users["maya"], R_)]
    assert "for restricted case" not in users["maya"].get(f"/api/cases/{A}").text


# ---------------------------------------------------------------- who may create
def test_create_permissions(env, users):
    before = tasks(users["maya"])
    r = post(users["kabir"], users["kabir"])
    assert r.status_code == 403, ("reviewer", r.status_code, r.text)
    r = post(users["leena"], users["arjun"])
    assert r.status_code == 404, ("other firm", r.status_code, r.text)
    r = post(users["nisha"], users["arjun"], cid=R_)
    assert r.status_code == 404, ("same firm, not a member", r.status_code, r.text)
    r = post(users["maya"], users["arjun"], cid="NO-SUCH-CASE")
    assert r.status_code == 404, ("unknown case", r.status_code, r.text)
    assert tasks(users["maya"]) == before
    assert tasks(users["maya"], R_) == []
    make(users["maya"], users["arjun"]); make(users["arjun"], users["maya"]); make(users["nisha"], users["nisha"])


@pytest.mark.parametrize("body", [{"title": ""}, {"title": "x", "due_date": "2026-02-30"}, {"title": "x", "branch_id": "br_nope"}])
def test_non_member_learns_nothing_from_an_invalid_body(env, users, body):
    r = users["leena"].post(f"/api/cases/{A}/tasks", {"assignee_id": users["arjun"].id, **body})
    assert r.status_code == 404, (r.status_code, r.text)


def test_removed_member_cannot_create(env, users):
    remove(users, "nisha")
    r = post(users["nisha"], users["arjun"], "after removal")
    assert r.status_code in (403, 404), (r.status_code, r.text)
    assert "after removal" not in users["maya"].get(f"/api/cases/{A}").text


# ---------------------------------------------------------------- validation
@pytest.mark.parametrize("title", ["", "   ", " \t\r\n ", "x" * 201, "  " + "x" * 201 + "  "],
                         ids=["empty", "spaces", "whitespace", "201", "201-padded"])
def test_bad_title_is_400(env, users, title):
    before = tasks(users["maya"])
    r = post(users["maya"], users["arjun"], title)
    assert r.status_code == 400, (r.status_code, r.text[:200])
    assert tasks(users["maya"]) == before


@pytest.mark.parametrize("sent,stored", [
    ("x", "x"), ("y" * 200, "y" * 200), ("   " + "z" * 200 + "\n\t ", "z" * 200),
    ("  trim me  ", "trim me"), ("अ" * 200, "अ" * 200), ("😀" * 200, "😀" * 200),
    ("<b>\"quote\"</b> '; DROP TABLE cases;--", "<b>\"quote\"</b> '; DROP TABLE cases;--")],
    ids=["1", "200", "200-padded", "trim", "hindi-200", "emoji-200", "markup"])
def test_good_title_is_trimmed_and_round_trips(env, users, sent, stored):
    tid = make(users["maya"], users["arjun"], sent)
    assert by_id(users["maya"], tid)["title"] == stored


@pytest.mark.parametrize("bad", ["2026-02-30", "2027-02-29", "2026-13-01", "2026-00-10", "2026-04-31",
                                 "tomorrow", "31-12-2026", "2026/12/31", "0000-01-01"])
def test_impossible_date_is_400_on_create_and_patch(env, users, bad):
    before = tasks(users["maya"])
    r = post(users["maya"], users["arjun"], due_date=bad)
    assert r.status_code == 400, ("create", bad, r.status_code, r.text[:200])
    assert tasks(users["maya"]) == before
    tid = make(users["maya"], users["arjun"], due_date="2027-03-01")
    r = patch(users["maya"], tid, due_date=bad)
    assert r.status_code == 400, ("patch", bad, r.status_code, r.text[:200])
    assert by_id(users["maya"], tid)["due_date"] == "2027-03-01"


@pytest.mark.parametrize("odd,canonical", [("20270105", "2027-01-05"), ("2027-W01-1", "2027-01-04"),
                                           ("2027-1-5", "2027-01-05"), ("2027-01-05T10:00:00", "2027-01-05"),
                                           ("\uff12\uff10\uff12\uff17-01-05", "2027-01-05"), (" 2027-01-05 ", "2027-01-05")])
def test_other_date_spellings_are_refused_or_stored_as_yyyy_mm_dd(env, users, odd, canonical):
    r = post(users["maya"], users["arjun"], due_date=odd)
    assert r.status_code in (200, 400), (r.status_code, r.text[:200])
    if r.status_code == 200:
        got = by_id(users["maya"], r.json()["id"])["due_date"]
        assert got == canonical, f"sent {odd!r}, GET shows {got!r}"
    tid = make(users["maya"], users["arjun"])
    r = patch(users["maya"], tid, due_date=odd)
    assert r.status_code in (200, 400), (r.status_code, r.text[:200])
    got = by_id(users["maya"], tid)["due_date"]
    assert got == (canonical if r.status_code == 200 else None), f"PATCH {odd!r}, GET shows {got!r}"


def test_leap_day_is_accepted(env, users):
    tid = make(users["maya"], users["arjun"], due_date="2028-02-29")
    assert by_id(users["maya"], tid)["due_date"] == "2028-02-29"


@pytest.mark.parametrize("who,cid", [("leena", A), ("nisha", R_), ("kabir", R_), (None, A)],
                         ids=["other-firm", "not-in-case", "reviewer-of-another-case", "unknown-user"])
def test_assignee_without_access_is_400_on_create_and_refused_on_patch(env, users, who, cid):
    target = users[who].id if who else "NO-SUCH-USER"
    before = tasks(users["maya"], cid)
    r = post(users["maya"], target, cid=cid)
    assert r.status_code == 400, (r.status_code, r.text[:200])
    assert tasks(users["maya"], cid) == before
    tid = make(users["maya"], users["arjun"], cid=cid)
    r = patch(users["maya"], tid, assignee_id=target, done=True)
    assert 400 <= r.status_code < 500, (r.status_code, r.text[:200])
    t = by_id(users["maya"], tid, cid)
    assert t["assignee_id"] == users["arjun"].id and t["done"] is False, "refused PATCH changed something"


def test_stray_cross_firm_editor_row_gives_no_assignment(env, users, conn):
    conn.execute("INSERT INTO memberships(user_id,case_id,role,granted_at) VALUES(?,?, 'editor', 1)", (users["leena"].id, A))
    r = post(users["maya"], users["leena"])
    assert r.status_code == 400, (r.status_code, r.text[:200])


def test_disabled_account_cannot_be_assigned(env, users, conn):
    conn.execute("UPDATE users SET active=0 WHERE id=?", (users["nisha"].id,))
    r = post(users["maya"], users["nisha"])
    assert r.status_code == 400, (r.status_code, r.text[:200])


@pytest.mark.parametrize("kind", ["unknown", "document-id", "restricted-case", "other-firm"])
def test_draft_must_belong_to_this_case(env, users, conn, kind):
    did, main, _ = env.ids["agreement_doc"]
    if kind == "unknown":
        bid = "br_does_not_exist"
    elif kind == "document-id":
        bid = did
    elif kind == "restricted-case":
        _, bid = restricted_doc(conn, users)          # maya and arjun CAN read it, it is just the wrong case
    else:
        _, bid, _ = F.import_as_document(conn, users["leena"].id, env.ids["09_malabar_supplier_agreement.docx"]["file_id"])
    before = tasks(users["maya"])
    for who in ("maya", "arjun"):
        r = post(users[who], users["arjun"], branch_id=bid)
        assert r.status_code == 404, (who, r.status_code, r.text[:200])
    assert tasks(users["maya"]) == before


@pytest.mark.parametrize("body", [{"title": "a\ud800b"}, {"title": "ok", "due_date": "\ud800"}, {"title": "ok", "branch_id": "\ud800"},
                                  {"title": "ok", "assignee_id": "\ud800"}],
                         ids=["title", "due_date", "branch_id", "assignee_id"])
def test_unpaired_surrogate_is_a_client_error_not_a_crash(env, users, body):
    m = users["maya"]
    before = tasks(m)
    raw = json.dumps({"assignee_id": users["arjun"].id, **body})            # ASCII-escaped, valid JSON on the wire
    head = {**m.h, "Content-Type": "application/json"}
    r = m.c.post(f"/api/cases/{A}/tasks", content=raw, headers=head)
    assert r.status_code < 500, (r.status_code, r.text[:200])
    after = tasks(m)                                          # case home must still load whatever was accepted
    if r.status_code != 200:
        assert after == before
    tid = make(m, users["arjun"])
    for patch_body in ({"due_date": "\ud800"}, {"assignee_id": "\ud800"}):
        r = m.c.patch(f"/api/tasks/{tid}", content=json.dumps(patch_body), headers=head)
        assert r.status_code < 500, (patch_body, r.status_code, r.text[:200])
        case(m)


def test_empty_assignee_is_never_stored(env, users):
    before = tasks(users["maya"])
    r = post(users["maya"], "")
    assert r.status_code == 400, (r.status_code, r.text[:200])
    assert tasks(users["maya"]) == before
    tid = make(users["maya"], users["arjun"])
    r = patch(users["maya"], tid, assignee_id="")
    assert r.status_code < 500, (r.status_code, r.text[:200])
    assert by_id(users["maya"], tid)["assignee_id"] == users["arjun"].id


# ---------------------------------------------------------------- PATCH by partners / editors
def test_partner_and_editor_patch_only_what_they_send(env, users):
    tid = make(users["maya"], users["kabir"], "patch me", due_date="2027-04-01", branch_id=env.ids["agreement_doc"][1])

    def state():
        t = by_id(users["maya"], tid)
        return t["done"], t["assignee_id"], t["due_date"], t["title"], t["branch_id"]

    main = env.ids["agreement_doc"][1]
    assert patch(users["arjun"], tid, done=True).status_code == 200
    assert state() == (True, users["kabir"].id, "2027-04-01", "patch me", main)
    assert patch(users["nisha"], tid, assignee_id=users["nisha"].id).status_code == 200
    assert state() == (True, users["nisha"].id, "2027-04-01", "patch me", main)
    assert patch(users["maya"], tid, due_date="2027-05-02").status_code == 200
    assert state() == (True, users["nisha"].id, "2027-05-02", "patch me", main)
    assert patch(users["maya"], tid, done=False).status_code == 200
    assert state() == (False, users["nisha"].id, "2027-05-02", "patch me", main)
    assert users["maya"].patch(f"/api/tasks/{tid}", {}).status_code == 200
    assert state() == (False, users["nisha"].id, "2027-05-02", "patch me", main)
    assert patch(users["arjun"], tid, due_date="").status_code == 200
    assert state() == (False, users["nisha"].id, None, "patch me", main)


@pytest.mark.parametrize("bad", [{"due_date": "2027-02-30"}, {"assignee_id": "NO-SUCH-USER"}])
def test_mixed_good_and_bad_patch_changes_nothing(env, users, bad):
    tid = make(users["maya"], users["arjun"], due_date="2027-04-01")
    before = by_id(users["maya"], tid)
    r = patch(users["maya"], tid, **{"done": True, **bad})
    assert 400 <= r.status_code < 500, (r.status_code, r.text[:200])
    assert by_id(users["maya"], tid) == before


def test_non_members_and_unknown_tasks(env, users):
    a = make(users["maya"], users["arjun"])
    r_task = make(users["maya"], users["arjun"], cid=R_)
    before = (tasks(users["maya"]), tasks(users["maya"], R_))
    for who, tid in (("leena", a), ("nisha", r_task), ("kabir", r_task), ("leena", r_task)):
        r = patch(users[who], tid, done=True)
        assert r.status_code == 404, (who, "patch", r.status_code, r.text[:200])
        r = users[who].delete(f"/api/tasks/{tid}")
        assert r.status_code in (403, 404), (who, "delete", r.status_code, r.text[:200])
    assert patch(users["maya"], "task_nope", done=True).status_code == 404
    assert users["maya"].delete("/api/tasks/task_nope").status_code == 404
    assert (tasks(users["maya"]), tasks(users["maya"], R_)) == before


def test_without_a_session_nothing_happens(env, users):
    tid = make(users["maya"], users["arjun"])
    before = by_id(users["maya"], tid)
    c = users["maya"].c
    assert c.post(f"/api/cases/{A}/tasks", json={"title": "anon", "assignee_id": users["arjun"].id}).status_code == 401
    assert c.patch(f"/api/tasks/{tid}", json={"done": True}).status_code == 401
    assert c.delete(f"/api/tasks/{tid}").status_code == 401
    assert by_id(users["maya"], tid) == before


# ---------------------------------------------------------------- invited reviewer
def test_reviewer_marks_own_task_done_and_nothing_else(env, users):
    k = users["kabir"]
    own = make(users["maya"], k, "kabir own", due_date="2027-04-01")
    other = make(users["maya"], users["arjun"], "arjun secret", due_date="2027-04-02")
    assert patch(k, own, done=True).status_code == 200
    assert by_id(users["maya"], own)["done"] is True
    assert patch(k, own, done=False).status_code == 200
    assert by_id(users["maya"], own)["done"] is False
    before = tasks(users["maya"])
    refused = [{"assignee_id": users["arjun"].id}, {"due_date": "2027-09-09"}, {"due_date": ""},
               {"done": True, "assignee_id": users["arjun"].id}, {"done": True, "due_date": "2027-09-09"},
               {"done": True, "due_date": ""}]
    for body in refused:
        r = k.patch(f"/api/tasks/{own}", body)
        assert r.status_code == 403, ("own", body, r.status_code, r.text[:200])
        assert tasks(users["maya"]) == before, ("own changed", body)
    for body in [{"done": True}, {"done": False}, {"assignee_id": k.id}, *refused]:
        r = k.patch(f"/api/tasks/{other}", body)
        assert r.status_code == 404, ("other", body, r.status_code, r.text[:200])
        assert tasks(users["maya"]) == before, ("other changed", body)


def test_reviewer_cannot_delete_even_own_task(env, users):
    own = make(users["maya"], users["kabir"])
    other = make(users["maya"], users["arjun"])
    for tid in (own, other):
        r = users["kabir"].delete(f"/api/tasks/{tid}")
        assert r.status_code in (403, 404), (r.status_code, r.text[:200])
        by_id(users["maya"], tid)


def test_reviewer_sees_only_own_tasks(env, users):
    mine = make(users["maya"], users["kabir"], "visible to kabir")
    other = make(users["maya"], users["arjun"], "HIDDEN-FROM-REVIEWER")
    listed = tasks(users["kabir"])
    assert [t["id"] for t in listed if t["id"] in (mine, other)] == [mine]
    assert all(t["assignee_id"] == users["kabir"].id for t in listed)
    text = users["kabir"].get(f"/api/cases/{A}").text
    assert "HIDDEN-FROM-REVIEWER" not in text and other not in text
    assert patch(users["maya"], mine, assignee_id=users["arjun"].id).status_code == 200
    assert mine not in [t["id"] for t in tasks(users["kabir"])]
    assert patch(users["kabir"], mine, done=True).status_code == 404


def test_reviewer_activity_has_no_task_entries(env, users):
    mine = make(users["maya"], users["kabir"])
    other = make(users["maya"], users["arjun"])
    patch(users["kabir"], mine, done=True)
    patch(users["maya"], other, done=True)
    users["maya"].delete(f"/api/tasks/{other}")
    assert _rows("SELECT 1 FROM audit_log WHERE case_id=? AND action LIKE 'task.%'", A), "no task.* audit rows: check is vacuous"
    assert [e for e in case(users["maya"])["activity"] if e["action"].startswith("task.")], "control: partner sees task entries"
    acts = [e["action"] for e in case(users["kabir"])["activity"]]
    assert acts, "reviewer activity is empty: the filter check would be vacuous"
    assert [a for a in acts if a.startswith("task.")] == []


def test_outside_firm_reviewer_can_be_assigned_and_sees_only_that(env, users):
    hidden = make(users["maya"], users["arjun"], "firm-only matter")
    invite_leena(users)
    mine = make(users["maya"], users["leena"], "please review")
    assert [t["id"] for t in tasks(users["leena"])] == [mine]
    assert patch(users["leena"], mine, done=True).status_code == 200
    assert patch(users["leena"], hidden, done=True).status_code == 404
    assert post(users["leena"], users["leena"]).status_code == 403
    assert not [e for e in case(users["leena"])["activity"] if e["action"].startswith("task.")]


def test_demoted_editor_loses_task_rights_at_once(env, users):
    own = make(users["maya"], users["nisha"], "nisha own")
    other = make(users["maya"], users["arjun"], "not for nisha any more")
    set_role(users, "nisha", "invited_reviewer")
    ids = [t["id"] for t in tasks(users["nisha"])]
    assert own in ids and other not in ids
    assert post(users["nisha"], users["nisha"]).status_code == 403
    assert patch(users["nisha"], own, due_date="2027-01-01").status_code == 403
    assert patch(users["nisha"], other, done=True).status_code == 404
    assert users["nisha"].delete(f"/api/tasks/{own}").status_code in (403, 404)
    by_id(users["maya"], own)
    assert patch(users["nisha"], own, done=True).status_code == 200


def test_reviewer_extra_fields_and_empty_bodies(env, users):
    k = users["kabir"]
    own = make(users["maya"], k, "original", due_date="2027-04-01")
    other = make(users["maya"], users["arjun"])
    before = by_id(users["maya"], own)
    r = k.patch(f"/api/tasks/{own}", {"done": True, "title": "rewritten", "branch_id": env.ids["agreement_doc"][1]})
    assert r.status_code < 500
    assert by_id(users["maya"], own) == ({**before, "done": True} if r.status_code == 200 else before)
    assert k.patch(f"/api/tasks/{other}", {}).status_code == 404
    assert k.patch(f"/api/tasks/{own}", {"due_date": "2027-02-30"}).status_code == 403
    assert k.patch(f"/api/tasks/{own}", {"assignee_id": "NO-SUCH-USER"}).status_code == 403
    assert k.patch(f"/api/tasks/{other}", {"due_date": "2027-02-30"}).status_code == 404


def test_outsiders_get_the_same_answer_for_invalid_patches(env, users):
    tid = make(users["maya"], users["arjun"])
    for body in ({"due_date": "2027-02-30"}, {"assignee_id": "NO-SUCH-USER"}, {}):
        r = users["leena"].patch(f"/api/tasks/{tid}", body)
        assert r.status_code == 404, (body, r.status_code, r.text[:200])
    remove(users, "nisha")
    for body in ({"due_date": "2027-02-30"}, {"assignee_id": "NO-SUCH-USER"}, {"done": True}):
        r = users["nisha"].patch(f"/api/tasks/{tid}", body)          # a task that was never theirs
        assert r.status_code == 403 and r.json().get("code") == "access_revoked", (body, r.status_code, r.text[:200])


# ---------------------------------------------------------------- removal
@pytest.mark.parametrize("who", ["nisha", "kabir"])
def test_removed_person_gets_access_revoked_and_changes_nothing(env, users, who):
    tid = make(users["maya"], users[who], due_date="2027-04-01")
    before = by_id(users["maya"], tid)
    remove(users, who)
    for body in ({"done": True}, {"due_date": ""}, {"assignee_id": users["arjun"].id}):
        r = users[who].patch(f"/api/tasks/{tid}", body)
        assert r.status_code == 403, (body, r.status_code, r.text[:200])
        assert r.json().get("code") == "access_revoked", r.text[:200]
    r = users[who].delete(f"/api/tasks/{tid}")
    assert r.status_code in (403, 404), (r.status_code, r.text[:200])
    after = by_id(users["maya"], tid)
    assert after == {**before, "assignee_active": False}


def test_task_of_removed_person_stays_and_can_be_handed_over(env, users):
    tid = make(users["maya"], users["nisha"], "left behind", due_date="2027-04-01")
    keep = make(users["maya"], users["arjun"], cid=R_)
    remove(users, "nisha")
    t = by_id(users["arjun"], tid)
    assert t["assignee_active"] is False and t["assignee_id"] == users["nisha"].id and t["assignee"] == "Nisha Verma"
    assert patch(users["arjun"], tid, done=True).status_code == 200          # any task of the case can still be changed
    assert patch(users["arjun"], tid, due_date="2027-06-01").status_code == 200
    r = post(users["maya"], users["nisha"])
    assert r.status_code == 400, (r.status_code, r.text[:200])
    assert patch(users["arjun"], tid, assignee_id=users["maya"].id).status_code == 200
    t = by_id(users["maya"], tid)
    assert t["assignee_active"] is True and t["assignee_id"] == users["maya"].id and t["done"] is True
    r = patch(users["maya"], tid, assignee_id=users["nisha"].id)
    assert 400 <= r.status_code < 500, (r.status_code, r.text[:200])
    assert by_id(users["maya"], keep, R_)["assignee_active"] is True


def test_assignee_active_is_per_case(env, users):
    in_a = make(users["maya"], users["arjun"])
    in_r = make(users["maya"], users["arjun"], cid=R_)
    remove(users, "arjun", R_)
    assert by_id(users["maya"], in_a)["assignee_active"] is True
    assert by_id(users["maya"], in_r, R_)["assignee_active"] is False


# ---------------------------------------------------------------- delete
@pytest.mark.parametrize("who", ["maya", "arjun"])
def test_partner_and_editor_can_delete(env, users, who):
    tid = make(users["maya"], users["nisha"])
    stays = make(users["maya"], users["nisha"])
    r = users[who].delete(f"/api/tasks/{tid}")
    assert r.status_code in (200, 204), (r.status_code, r.text[:200])
    ids = [t["id"] for t in tasks(users["maya"])]
    assert tid not in ids and stays in ids
    assert users[who].delete(f"/api/tasks/{tid}").status_code == 404
    assert patch(users[who], tid, done=True).status_code == 404


# ---------------------------------------------------------------- secrecy of titles
def _exercise_titles(maya_post, others_post, do_patch, do_delete, ids, marker):
    """Create, change, delete and a set of refused requests, all carrying the marker."""
    good = {"title": f"  {marker} good  ", "assignee_id": ids["arjun"], "due_date": "2027-01-01"}
    tid = maya_post(good).json()["id"]
    gone = maya_post({**good, "title": f"{marker} gone"}).json()["id"]
    do_patch(tid, {"done": True, "assignee_id": ids["nisha"]})
    do_patch(tid, {"due_date": "not-a-date", "title": f"{marker} patched"})
    do_delete(gone)
    maya_post({**good, "title": marker + "x" * 201})
    maya_post({**good, "due_date": "2026-02-30"})
    maya_post({**good, "assignee_id": "NO-SUCH-USER"})
    maya_post({**good, "assignee_id": 12345})
    maya_post({**good, "branch_id": "br_nope"})
    for p in others_post:
        p(good)
    return tid


def _find_in_database(marker):
    c = db.connect()
    hits = []
    try:
        for (name,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            for row in c.execute(f'SELECT * FROM "{name}"').fetchall():
                for v in tuple(row):
                    raw = bytes(v) if isinstance(v, (bytes, memoryview)) else str(v).encode("utf8")
                    if marker.encode() in raw:
                        hits.append(name)
    finally:
        c.close()
    return sorted(set(hits))


def _sealed_with_case_key(marker):
    """Unreadable is not enough (base64 is unreadable too): some new-table value must open with the case key."""
    schema = (Path(__file__).resolve().parents[1] / "app" / "schema.sql").read_text(encoding="utf-8")
    ref = sqlite3.connect(":memory:")
    ref.executescript(schema)
    old = {r[0] for r in ref.execute("SELECT name FROM sqlite_master")}
    ref.close()
    c = db.connect()
    try:
        names = [n for (n,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                 if n not in old and not n.startswith("sqlite_")]
        for name in names:
            for row in c.execute(f'SELECT * FROM "{name}"').fetchall():
                for v in tuple(row):
                    try:
                        if marker.encode() in crypto.unseal(c, A, v):
                            return True
                    except Exception:
                        pass
        return False
    finally:
        c.close()


def test_title_never_readable_in_database_files_or_logs(env, users, caplog, capfd):
    marker = "ZQXMARKER-7f3a9c"
    caplog.set_level(logging.DEBUG)
    ids = {n: users[n].id for n in users}
    path = f"/api/cases/{A}/tasks"
    tid = _exercise_titles(lambda b: users["maya"].post(path, b), [lambda b: users["kabir"].post(path, b), lambda b: users["leena"].post(path, b)],
                           lambda t, b: users["maya"].patch(f"/api/tasks/{t}", b), lambda t: users["maya"].delete(f"/api/tasks/{t}"), ids, marker)
    users["kabir"].patch(f"/api/tasks/{tid}", {"done": True})
    assert by_id(users["maya"], tid)["title"] == f"{marker} good"
    assert _find_in_database("Sahyadri"), "positive control: the scanner must find known plain text"
    assert _find_in_database(marker) == []
    assert _sealed_with_case_key(marker), "no stored value decrypts (case A key) to the title"
    on_disk = [p.name for p in env.tmp.rglob("*") if p.is_file() and marker.encode() in p.read_bytes()]
    assert on_disk == [], on_disk
    out = capfd.readouterr()
    assert marker not in caplog.text, "title in log records"
    assert marker not in out.out + out.err, "title printed to stdout/stderr"


def test_title_not_in_real_server_log_output(env, users, tmp_path):
    """A real uvicorn process at debug log level; all of its output is captured."""
    marker = "ZQXSERVERLOG-51be02"
    log, port = tmp_path / "server.log", free_port()
    proc_env = {**os.environ, "APP_DATA_DIR": str(env.tmp), "NO_AI_LOOP": "1", "PYTHONUTF8": "1", "GEMINI_API_KEY": ""}
    with open(log, "wb") as out:
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "debug"],
                                cwd=BACKEND, env=proc_env, stdout=out, stderr=subprocess.STDOUT)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=20) as c:
                for _ in range(100):
                    try:
                        if c.get("/api/health").status_code == 200:
                            break
                    except httpx.HTTPError:
                        time.sleep(0.2)
                who = {n: Who(c, n) for n in ("maya", "arjun", "nisha", "kabir", "leena")}
                ids = {n: who[n].id for n in who}
                path = f"/api/cases/{A}/tasks"
                tid = _exercise_titles(lambda b: who["maya"].post(path, b), [lambda b: who["kabir"].post(path, b), lambda b: who["leena"].post(path, b)],
                                       lambda t, b: who["maya"].patch(f"/api/tasks/{t}", b), lambda t: who["maya"].delete(f"/api/tasks/{t}"), ids, marker)
                assert marker in who["maya"].get(f"/api/cases/{A}").text and tid
        finally:
            proc.kill()
            proc.wait(timeout=10)
    text = log.read_text(encoding="utf8", errors="replace")
    assert f"/api/cases/{A}/tasks" in text, "positive control: the server log was captured"
    assert marker not in text


# ---------------------------------------------------------------- database from before the feature
def test_old_database_gets_task_storage_at_startup_and_keeps_data(env):
    schema = (Path(__file__).resolve().parents[1] / "app" / "schema.sql").read_text(encoding="utf-8")
    ref = sqlite3.connect(":memory:")
    ref.executescript(schema)
    old_names = {r[0] for r in ref.execute("SELECT name FROM sqlite_master")}
    ref.close()
    raw = sqlite3.connect(env.tmp / "workspace.db")
    extra = [(t, n) for t, n in raw.execute("SELECT type,name FROM sqlite_master ORDER BY type='table'")
             if n not in old_names and not n.startswith("sqlite_")]
    assert any(t == "table" for t, _ in extra), "no table beyond schema.sql: cannot simulate an old database"
    for kind, name in extra:
        raw.execute(f'DROP {kind.upper()} IF EXISTS "{name}"')
    raw.commit()
    tables = [n for (n,) in raw.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    counts = {n: raw.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in tables}
    raw.close()

    def now_counts():
        c = sqlite3.connect(env.tmp / "workspace.db")
        try:
            return {n: c.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in tables}
        finally:
            c.close()

    with TestClient(app, raise_server_exceptions=False) as c:
        assert now_counts() == counts, "startup changed existing data"
        maya, arjun = Who(c, "maya"), Who(c, "arjun")
        tid = make(maya, arjun, "made on an upgraded database", branch_id=env.ids["agreement_doc"][1])
        assert by_id(maya, tid)["title"] == "made on an upgraded database"
        assert patch(arjun, tid, done=True).status_code == 200
    with TestClient(app, raise_server_exceptions=False) as c:          # second start must not wipe it
        maya = Who(c, "maya")
        assert by_id(maya, tid)["done"] is True


# ---------------------------------------------------------------- working_now
@pytest.fixture
def rt(env):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def sockets(rt):
    opened = []

    def open_(user, branch=None):
        ws = rt.websocket_connect("/ws").__enter__()
        opened.append(ws)
        ws.send_text(json.dumps({"type": "auth", "token": user.h["Authorization"][7:]}))
        assert json.loads(ws.receive_text())["type"] == "auth_ok"
        if branch:
            ws.send_text(json.dumps({"type": "subscribe", "branch_id": branch}))
            for _ in range(10):
                if json.loads(ws.receive_text())["type"] in ("snapshot", "access_revoked", "error"):
                    break
        return ws

    def close(ws):
        opened.remove(ws)
        ws.__exit__(None, None, None)

    open_.close = close
    yield open_
    for ws in list(opened):
        close(ws)


def working(u, cid=A):
    return sorted((w["user_id"], w["branch_id"]) for w in case(u, cid)["working_now"])


def test_working_now_one_entry_per_person_per_draft(env, users, sockets):
    did, main, _ = env.ids["agreement_doc"]
    side = mkbranch(users["arjun"], env, "arjun-side")
    arjun, nisha, m = users["arjun"].id, users["nisha"].id, users["maya"]
    assert working(m) == []
    t1 = sockets(users["arjun"], main)
    t2 = sockets(users["arjun"], main)
    assert poll(lambda: working(m), [(arjun, main)]) == [(arjun, main)]
    entry = case(m)["working_now"][0]
    title = _rows("SELECT title FROM documents WHERE id=?", did)[0]["title"]
    assert (entry["name"], entry["document"], entry["branch"]) == ("Arjun Rao", title, "main"), entry
    sockets(users["arjun"], side)
    sockets(users["nisha"], main)
    want = sorted([(arjun, main), (arjun, side), (nisha, main)])
    assert poll(lambda: working(m), want) == want
    sockets.close(t1)
    time.sleep(0.3)
    assert working(m) == want, "closing one of two tabs must keep the person listed"
    sockets.close(t2)
    want = sorted([(arjun, side), (nisha, main)])
    assert poll(lambda: working(m), want) == want


def test_working_now_lists_an_invited_reviewer(env, users, sockets):
    main = env.ids["agreement_doc"][1]
    sockets(users["kabir"], main)
    want = [(users["kabir"].id, main)]
    assert poll(lambda: working(users["maya"]), want) == want


def test_working_now_empties_when_all_connections_close(env, users, sockets):
    main = env.ids["agreement_doc"][1]
    ws = sockets(users["nisha"], main)
    assert poll(lambda: working(users["maya"]), [(users["nisha"].id, main)])
    sockets.close(ws)
    assert poll(lambda: working(users["maya"]), []) == []


def test_working_now_ignores_unsubscribed_and_refused_sockets(env, users, sockets):
    main = env.ids["agreement_doc"][1]
    sockets(users["arjun"])                      # signed in, no draft open
    sockets(users["leena"], main)                # refused
    time.sleep(0.3)
    assert working(users["maya"]) == []


def test_working_now_does_not_cross_cases(env, users, conn, sockets):
    main = env.ids["agreement_doc"][1]
    _, r_bid = restricted_doc(conn, users)
    sockets(users["maya"], r_bid)
    want = [(users["maya"].id, r_bid)]
    assert poll(lambda: working(users["maya"], R_), want) == want
    assert working(users["maya"]) == [] and working(users["arjun"]) == []
    sockets(users["arjun"], main)
    a_want = [(users["arjun"].id, main)]
    assert poll(lambda: working(users["maya"]), a_want) == a_want
    assert working(users["maya"], R_) == want


@pytest.mark.parametrize("how", ["through-api", "membership-row-only", "account-disabled"])
def test_working_now_drops_a_person_who_lost_access(env, users, conn, sockets, how):
    main = env.ids["agreement_doc"][1]
    sockets(users["nisha"], main)
    want = [(users["nisha"].id, main)]
    assert poll(lambda: working(users["maya"]), want) == want
    if how == "through-api":
        remove(users, "nisha")
    elif how == "account-disabled":
        conn.execute("UPDATE users SET active=0 WHERE id=?", (users["nisha"].id,))
    else:                                        # no live notice is sent to the open socket
        conn.execute("UPDATE memberships SET revoked_at=? WHERE user_id=? AND case_id=?", (clock.now(), users["nisha"].id, A))
    assert poll(lambda: working(users["maya"]), []) == []
