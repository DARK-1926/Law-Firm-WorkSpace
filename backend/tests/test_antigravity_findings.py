"""Problems found by an Antigravity review of the new features. Each test failed before its fix.
(Written by the same author as the fixes, unlike the four files written independently from descriptions.)"""
import time

from conftest import A
from test_audit_bugs import rt, sock, until_pong          # noqa: F401  (fixtures)
from test_firm_only_comments import old_copy, start_server
from test_replies_for_you import comment, comments, main_branch, notes, reply


def updates(s, marker, wait=0.0):
    """Updates received so far; with `wait`, keep asking that many seconds until one arrives. Never blocks."""
    stop = time.monotonic() + wait
    while True:
        got = [m for m in until_pong(s, marker) if m["type"] == "update"]
        if got or time.monotonic() >= stop:
            return got
        time.sleep(0.05)


def test_firm_members_get_a_firm_only_comment_live_and_the_reviewer_gets_nothing(env, users, sock):
    bid = main_branch(env)
    maya, kabir = sock(users["maya"], bid), sock(users["kabir"], bid)
    until_pong(maya, 1), until_pong(kabir, 2)
    comment(users["arjun"], bid, "firm only, live", internal=True)
    assert updates(maya, 3, wait=5), "a partner heard nothing"      # the push tells the screen to reload its comments
    time.sleep(0.5)
    assert updates(kabir, 4) == []


def test_upgrade_keeps_a_former_editor_s_old_comments_in_the_firm(env, users, tmp_path, monkeypatch):
    bid = main_branch(env)
    written_as_editor = comment(users["nisha"], bid, "firm strategy, written as editor")
    by_reviewer = comment(users["kabir"], bid, "from the reviewer")
    assert users["maya"].patch(f"/api/cases/{A}/members/{users['nisha'].id}", {"role": "invited_reviewer"}).status_code == 200
    old = tmp_path / "old.db"
    old_copy(env.tmp / "workspace.db", old).close()
    monkeypatch.setenv("APP_DB_PATH", str(old))
    start_server()
    seen = comments(users["kabir"], bid)
    assert by_reviewer in seen and written_as_editor not in seen


def test_resolved_comments_leave_for_you(env, users):
    bid = main_branch(env)
    mention = comment(users["maya"], bid, "please look", mentions=[users["nisha"].id])
    mine = comment(users["nisha"], bid, "my question")
    answer = reply(users["arjun"], mine, "answered")
    assert set(notes(users["nisha"])) == {mention, answer}
    for cid in (mention, mine):
        assert users["maya"].post(f"/api/comments/{cid}/resolved").status_code == 200
    assert notes(users["nisha"]) == {}
