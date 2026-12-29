"""Replies, mentions and the "for you" list: written from the SPEC, before the feature exists.

Only the public API is used, apart from the audit-log check and the upgrade test (which reuses the frozen
older schema of test_firm_only_comments).

Note for readers: before the feature, POST /api/comments/{id}/replies and /seen are caught by the
/{id}/{state} route and answer 400. So every test that expects a 400 first proves that a good request works.
"""
import json

import pytest

from app import clock, db
from conftest import A, R_
from helpers import block, edit, head, mkbranch

SELLER = "The Seller"


# ---------------------------------------------------------------------------------------------- helpers
def main_branch(env):
    return env.ids["agreement_doc"][1]


def tick():
    """Timestamps can tie on a fast machine, so move the clock between things whose order is checked."""
    clock.advance(2)


def name_of(u):
    return u.get("/api/me").json()["user"]["name"]


def post_comment(u, bid, body, **extra):
    block_id = block(u, bid, SELLER)["id"]
    return u.post(f"/api/branches/{bid}/comments", {"block_id": block_id, "body": body, **extra})


def comment(u, bid, body, **extra):
    r = post_comment(u, bid, body, **extra)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def post_reply(u, cid, body, **extra):
    return u.post(f"/api/comments/{cid}/replies", {"body": body, **extra})


def reply(u, cid, body, **extra):
    r = post_reply(u, cid, body, **extra)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def comments(u, bid):
    """id -> top-level comment, as this user sees the draft."""
    return {c["id"]: c for c in head(u, bid)["comments"]}


def replies(u, bid, cid):
    return comments(u, bid)[cid]["replies"]


def for_you(u, case=A):
    r = u.get(f"/api/cases/{case}")
    assert r.status_code == 200, r.text
    assert "for_you" in r.json(), "GET /api/cases/{id} has no for_you list"
    return r.json()["for_you"]


def notes(u):
    """for_you without review items: comment_id -> item. Also proves no comment is listed twice."""
    items = [i for i in for_you(u) if i["kind"] != "review"]
    assert len({i["comment_id"] for i in items}) == len(items), items
    return {i["comment_id"]: i for i in items}


def review_items(u):
    return [i for i in for_you(u) if i["kind"] == "review"]


def seen(u, cid):
    return u.post(f"/api/comments/{cid}/seen")


def remove(users, who):
    r = users["maya"].delete(f"/api/cases/{A}/members/{users[who].id}")
    assert r.status_code == 200, r.text


def set_role(users, who, role, by="maya"):
    r = users[by].patch(f"/api/cases/{A}/members/{users[who].id}", {"role": role})
    assert r.status_code == 200, r.text


def submitted_review(env, users, title="Please check the cap", name="side"):
    source = mkbranch(users["arjun"], env, name)
    b = block(users["arjun"], source, SELLER)
    edit(users["arjun"], source, b["id"], b["markup"].replace("3,000,000", "4,000,000"))
    r = users["arjun"].post("/api/reviews", {"source_branch_id": source, "target_branch_id": main_branch(env), "title": title})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    assert users["arjun"].post(f"/api/reviews/{rid}/submit").status_code == 200
    return rid, source


def approve(users, rid):
    pv = users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": {}})
    assert pv.status_code == 200, pv.text
    r = users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv.json()["id"]})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------------------------- replies
def test_reply_is_listed_under_its_parent_and_not_as_a_comment(env, users):
    bid = main_branch(env)
    parent = comment(users["arjun"], bid, "PARENT")
    other = comment(users["arjun"], bid, "NO-REPLIES")
    rid = reply(users["nisha"], parent, "ANSWER")
    listed = comments(users["maya"], bid)
    assert set(listed) == {parent, other}, "a reply must not be a top-level comment"
    [got] = listed[parent]["replies"]
    assert (got["id"], got["author"], got["body"]) == (rid, name_of(users["nisha"]), "ANSWER")
    assert isinstance(got["created_at"], (int, float))
    assert listed[other]["replies"] == []


def test_replies_are_oldest_first(env, users):
    bid = main_branch(env)
    parent = comment(users["arjun"], bid, "PARENT")
    sent = []
    for who, body in (("nisha", "one"), ("maya", "two"), ("arjun", "three")):
        tick()
        sent.append(reply(users[who], parent, body))
    got = replies(users["arjun"], bid, parent)
    assert [x["id"] for x in got] == sent
    assert [x["body"] for x in got] == ["one", "two", "three"]


@pytest.mark.parametrize("who", ["maya", "arjun", "nisha", "kabir"])
def test_everyone_who_may_comment_may_reply(env, users, who):
    bid = main_branch(env)
    parent = comment(users["arjun"], bid, "PARENT", internal=False)
    reply(users[who], parent, f"from {who}")
    assert [x["body"] for x in replies(users["maya"], bid, parent)] == [f"from {who}"]


def test_reply_to_a_reply_is_refused(env, users):
    bid = main_branch(env)
    parent = comment(users["arjun"], bid, "PARENT")
    child = reply(users["nisha"], parent, "child")
    r = post_reply(users["maya"], child, "grandchild")
    assert r.status_code == 400, r.text
    assert [x["body"] for x in replies(users["maya"], bid, parent)] == ["child"]
    assert "grandchild" not in users["maya"].get(f"/api/branches/{bid}").text


@pytest.mark.parametrize("empty", ["", "  \n "])
def test_empty_reply_is_refused(env, users, empty):
    bid = main_branch(env)
    parent = comment(users["arjun"], bid, "PARENT")
    reply(users["nisha"], parent, "real words")
    r = post_reply(users["nisha"], parent, empty)
    assert r.status_code == 400, r.text
    assert [x["body"] for x in replies(users["maya"], bid, parent)] == ["real words"]


def test_another_firm_cannot_reply(env, users):
    bid = main_branch(env)
    parent = comment(users["arjun"], bid, "PARENT", internal=False)
    reply(users["nisha"], parent, "allowed")
    r = post_reply(users["leena"], parent, "from another firm")
    assert r.status_code == 404, r.text
    assert [x["body"] for x in replies(users["maya"], bid, parent)] == ["allowed"]


def test_removed_member_cannot_reply(env, users):
    bid = main_branch(env)
    parent = comment(users["arjun"], bid, "PARENT")
    reply(users["nisha"], parent, "before removal")
    remove(users, "nisha")
    r = post_reply(users["nisha"], parent, "after removal")
    assert r.status_code == 403, r.text
    assert [x["body"] for x in replies(users["maya"], bid, parent)] == ["before removal"]


def test_invited_reviewer_cannot_reply_to_an_internal_comment(env, users):
    bid = main_branch(env)
    shared = comment(users["arjun"], bid, "SHARED", internal=False)
    internal = comment(users["arjun"], bid, "INTERNAL", internal=True)
    reply(users["kabir"], shared, "allowed")
    r = post_reply(users["kabir"], internal, "probing")
    assert r.status_code == 404, r.text
    assert replies(users["maya"], bid, internal) == []


def test_invited_reviewer_cannot_use_the_id_of_an_internal_reply(env, users):
    bid = main_branch(env)
    internal = comment(users["arjun"], bid, "INTERNAL", internal=True)
    child = reply(users["nisha"], internal, "INTERNAL-REPLY")
    r = post_reply(users["kabir"], child, "probing")
    assert r.status_code == 404, r.text
    assert seen(users["kabir"], child).status_code == 404
    assert "probing" not in users["maya"].get(f"/api/branches/{bid}").text


def test_a_reply_is_as_visible_as_its_parent(env, users):
    bid = main_branch(env)
    shared = comment(users["arjun"], bid, "SHARED", internal=False)
    internal = comment(users["arjun"], bid, "SECRET-PARENT", internal=True)
    open_reply = reply(users["nisha"], shared, "OPEN-REPLY")
    secret_reply = reply(users["nisha"], internal, "SECRET-REPLY")
    assert [x["id"] for x in replies(users["maya"], bid, internal)] == [secret_reply]
    assert [x["id"] for x in replies(users["kabir"], bid, shared)] == [open_reply]
    for url in (f"/api/branches/{bid}", f"/api/cases/{A}"):
        text = users["kabir"].get(url).text
        for secret in ("SECRET-PARENT", "SECRET-REPLY", internal, secret_reply):
            assert secret not in text, (url, secret)


def test_an_internal_reply_adds_nothing_to_the_reviewers_activity(env, users):
    bid = main_branch(env)
    shared = comment(users["arjun"], bid, "SHARED", internal=False)
    internal = comment(users["arjun"], bid, "INTERNAL", internal=True)
    activity = lambda: users["kabir"].get(f"/api/cases/{A}").json()["activity"]
    before = activity()
    tick()
    reply(users["nisha"], internal, "firm only answer")
    assert activity() == before
    open_reply = reply(users["nisha"], shared, "answer for all")
    assert [x["id"] for x in replies(users["kabir"], bid, shared)] == [open_reply]


def test_replies_are_not_open_comments_in_a_merge_preview(env, users):
    rid, source = submitted_review(env, users)
    parent = comment(users["arjun"], source, "INTERNAL-PARENT", internal=True)
    child = reply(users["nisha"], parent, "INTERNAL-CHILD")
    clause = block(users["arjun"], source, SELLER)["id"]
    assert users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": {}}).status_code == 200

    def open_ids():
        pv = users["maya"].get(f"/api/reviews/{rid}").json()["preview"]
        [change] = [c for c in pv["changes"] if c["block_id"] == clause]
        return [c["id"] for c in change["open_comments"]]

    assert open_ids() == [parent]
    text = users["kabir"].get(f"/api/reviews/{rid}").text
    assert "INTERNAL-CHILD" not in text and child not in text
    assert users["maya"].post(f"/api/comments/{parent}/resolved").status_code == 200
    assert open_ids() == []


# ---------------------------------------------------------------------------------------------- mentions
def test_mention_is_listed_for_the_person_mentioned(env, users):
    bid = main_branch(env)
    cid = comment(users["maya"], bid, "please look", mentions=[users["nisha"].id])
    [item] = for_you(users["nisha"])
    assert (item["kind"], item["comment_id"], item["branch_id"], item["by"], item["text"]) == (
        "mention", cid, bid, name_of(users["maya"]), "please look")
    assert item["review_id"] is None
    assert isinstance(item["ts"], (int, float))
    assert notes(users["arjun"]) == {} and notes(users["maya"]) == {}


def test_item_text_is_at_most_120_characters_from_the_start(env, users):
    body = "".join(f"word{i} " for i in range(80)).strip()
    cid = comment(users["maya"], main_branch(env), body, mentions=[users["nisha"].id])
    text = notes(users["nisha"])[cid]["text"]
    assert len(text) <= 120 and len(text) >= 60 and body.startswith(text), repr(text)


def test_mentioning_yourself_lists_nothing(env, users):
    cid = comment(users["maya"], main_branch(env), "note to self and Nisha",
                  mentions=[users["maya"].id, users["nisha"].id])
    assert list(notes(users["nisha"])) == [cid]
    assert notes(users["maya"]) == {}


def test_mention_in_a_reply(env, users):
    side = mkbranch(users["arjun"], env, "side")
    parent = comment(users["arjun"], side, "PARENT")
    tick()
    child = reply(users["nisha"], parent, "what do you think", mentions=[users["maya"].id])
    item = notes(users["maya"])[child]
    assert (item["kind"], item["branch_id"], item["by"], item["text"], item["review_id"]) == (
        "mention", side, name_of(users["nisha"]), "what do you think", None)
    assert parent not in notes(users["maya"])


def test_shared_comments_can_mention_across_firm_and_reviewer(env, users):
    bid = main_branch(env)
    to_reviewer = comment(users["arjun"], bid, "for the reviewer", internal=False, mentions=[users["kabir"].id])
    to_firm = comment(users["kabir"], bid, "for the firm", mentions=[users["maya"].id])
    assert notes(users["kabir"])[to_reviewer]["kind"] == "mention"
    assert notes(users["maya"])[to_firm]["kind"] == "mention"


BAD = ["other_firm", "unknown_user", "removed_member", "reviewer_on_internal", "reviewer_on_default"]


def bad_mention(users, case):
    """(id that must be refused, internal flag to send; None = leave it out)."""
    if case == "other_firm":
        return users["leena"].id, False
    if case == "unknown_user":
        return "no-such-user", False
    if case == "removed_member":
        remove(users, "nisha")
        return users["nisha"].id, False
    return users["kabir"].id, (True if case == "reviewer_on_internal" else None)


@pytest.mark.parametrize("case", BAD)
def test_comment_with_a_mention_that_is_not_allowed_saves_nothing(env, users, case):
    bid = main_branch(env)
    bad, internal = bad_mention(users, case)
    flag = {} if internal is None else {"internal": internal}
    r = post_comment(users["arjun"], bid, "MUST-NOT-BE-SAVED", mentions=[users["maya"].id, bad], **flag)
    assert r.status_code == 400, r.text
    assert "MUST-NOT-BE-SAVED" not in users["maya"].get(f"/api/branches/{bid}").text
    assert notes(users["maya"]) == {}


@pytest.mark.parametrize("case", ["other_firm", "unknown_user", "removed_member", "reviewer_on_internal"])
def test_reply_with_a_mention_that_is_not_allowed_saves_nothing(env, users, case):
    bid = main_branch(env)
    bad, internal = bad_mention(users, case)
    parent = comment(users["arjun"], bid, "PARENT", internal=bool(internal))
    ok = reply(users["arjun"], parent, "a good reply", mentions=[users["maya"].id])
    r = post_reply(users["arjun"], parent, "MUST-NOT-BE-SAVED", mentions=[users["maya"].id, bad])
    assert r.status_code == 400, r.text
    assert [x["id"] for x in replies(users["maya"], bid, parent)] == [ok]
    assert list(notes(users["maya"])) == [ok]


def test_the_same_person_mentioned_twice_is_listed_once(env, users):
    r = post_comment(users["maya"], main_branch(env), "twice", mentions=[users["nisha"].id, users["nisha"].id])
    assert r.status_code == 200, r.text
    assert [i["comment_id"] for i in for_you(users["nisha"])] == [r.json()["id"]]


# ---------------------------------------------------------------------------------------------- "reply" items
def test_reply_to_my_comment_is_listed(env, users):
    bid = main_branch(env)
    parent = comment(users["arjun"], bid, "my question")
    assert notes(users["arjun"]) == {}
    tick()
    child = reply(users["nisha"], parent, "my answer")
    [item] = for_you(users["arjun"])
    assert (item["kind"], item["comment_id"], item["branch_id"], item["by"], item["text"], item["review_id"]) == (
        "reply", child, bid, name_of(users["nisha"]), "my answer", None)
    assert notes(users["nisha"]) == {}


def test_only_the_writer_of_the_comment_hears_of_replies_and_not_of_their_own(env, users):
    bid = main_branch(env)
    parent = comment(users["arjun"], bid, "PARENT")
    tick()
    first = reply(users["nisha"], parent, "first")
    tick()
    own = reply(users["arjun"], parent, "my own follow up")
    tick()
    second = reply(users["maya"], parent, "second")
    assert [i["comment_id"] for i in for_you(users["arjun"])] == [second, first]
    assert own not in notes(users["arjun"])
    assert notes(users["nisha"]) == {}, "having replied earlier is not a reason to be told"


def test_reply_that_also_mentions_me_is_listed_once(env, users):
    parent = comment(users["arjun"], main_branch(env), "PARENT")
    child = reply(users["nisha"], parent, "answering you", mentions=[users["arjun"].id])
    [item] = for_you(users["arjun"])
    assert item["comment_id"] == child and item["kind"] in ("mention", "reply")


def test_invited_reviewer_hears_of_a_reply_to_their_comment(env, users):
    parent = comment(users["kabir"], main_branch(env), "reviewer question")
    child = reply(users["arjun"], parent, "firm answer")
    item = notes(users["kabir"])[child]
    assert (item["kind"], item["text"]) == ("reply", "firm answer")


# ---------------------------------------------------------------------------------------------- "review" items
def test_review_in_review_is_listed_for_partners_only(env, users):
    source = mkbranch(users["arjun"], env, "draft-only")
    r = users["arjun"].post("/api/reviews", {"source_branch_id": source, "target_branch_id": main_branch(env), "title": "Still a draft"})
    draft = r.json()["id"]
    assert review_items(users["maya"]) == [], "a Draft review is not waiting for anyone"
    rid, _ = submitted_review(env, users, "Please check the cap", "asked")
    [item] = review_items(users["maya"])
    assert (item["review_id"], item["comment_id"], item["text"], item["by"]) == (
        rid, None, "Please check the cap", name_of(users["arjun"]))
    assert isinstance(item["ts"], (int, float)) and draft != rid
    for who in ("arjun", "nisha", "kabir"):
        assert review_items(users[who]) == [], who


@pytest.mark.parametrize("outcome", ["approved", "changes_requested"])
def test_review_item_goes_away_when_the_review_leaves_in_review(env, users, outcome):
    rid, _ = submitted_review(env, users)
    assert [i["review_id"] for i in review_items(users["maya"])] == [rid]
    if outcome == "approved":
        approve(users, rid)
        assert review_items(users["maya"]) == []
        assert users["arjun"].post(f"/api/reviews/{rid}/merge").status_code == 200
    else:
        r = users["maya"].post(f"/api/reviews/{rid}/comments", {"body": "Please soften", "kind": "changes"})
        assert r.status_code == 200, r.text
    assert review_items(users["maya"]) == []


def test_review_item_comes_back_when_an_approval_lapses(env, users):
    rid, source = submitted_review(env, users)
    approve(users, rid)
    assert review_items(users["maya"]) == []
    b = block(users["arjun"], source, SELLER)
    edit(users["arjun"], source, b["id"], b["markup"].replace("4,000,000", "4,500,000"))
    assert [i["review_id"] for i in review_items(users["maya"])] == [rid]


def test_review_items_follow_the_current_partner_role(env, users):
    rid, _ = submitted_review(env, users)
    set_role(users, "arjun", "partner")
    assert [i["review_id"] for i in review_items(users["arjun"])] == [rid]
    set_role(users, "maya", "editor", by="arjun")
    assert review_items(users["maya"]) == []


# ---------------------------------------------------------------------------------------------- order, seen
def test_for_you_is_newest_first_across_kinds(env, users):
    bid = main_branch(env)
    mine = comment(users["maya"], bid, "partner question")
    tick()
    mention = comment(users["arjun"], bid, "look here", mentions=[users["maya"].id])
    tick()
    rid, _ = submitted_review(env, users)
    tick()
    answer = reply(users["nisha"], mine, "an answer")
    items = for_you(users["maya"])
    assert [(i["kind"], i["comment_id"] or i["review_id"]) for i in items] == [
        ("reply", answer), ("review", rid), ("mention", mention)]
    assert [i["ts"] for i in items] == sorted((i["ts"] for i in items), reverse=True)


def test_seen_removes_the_item_from_my_list_only(env, users):
    bid = main_branch(env)
    first = comment(users["maya"], bid, "both of you", mentions=[users["nisha"].id, users["arjun"].id])
    second = comment(users["maya"], bid, "and again", mentions=[users["nisha"].id])
    r = seen(users["nisha"], first)
    assert r.status_code == 200, r.text
    assert list(notes(users["nisha"])) == [second]
    assert list(notes(users["arjun"])) == [first]
    assert seen(users["nisha"], first).status_code == 200
    assert first in comments(users["nisha"], bid), "seen must not remove the comment itself"
    assert comments(users["nisha"], bid)[first]["state"] == "open"


def test_seen_works_on_a_single_reply(env, users):
    parent = comment(users["arjun"], main_branch(env), "PARENT")
    one = reply(users["nisha"], parent, "one")
    tick()
    two = reply(users["maya"], parent, "two")
    r = seen(users["arjun"], one)
    assert r.status_code == 200, r.text
    assert list(notes(users["arjun"])) == [two]


def test_seen_on_a_comment_leaves_its_replies_listed(env, users):
    parent = comment(users["arjun"], main_branch(env), "PARENT", mentions=[users["nisha"].id])
    child = reply(users["maya"], parent, "child", mentions=[users["nisha"].id])
    assert set(notes(users["nisha"])) == {parent, child}
    assert seen(users["nisha"], parent).status_code == 200
    assert list(notes(users["nisha"])) == [child]


def test_seen_obeys_visibility_and_access(env, users):
    bid = main_branch(env)
    internal = comment(users["arjun"], bid, "INTERNAL", internal=True)
    shared = comment(users["arjun"], bid, "SHARED", internal=False)
    assert seen(users["maya"], internal).status_code == 200
    assert seen(users["kabir"], shared).status_code == 200
    assert seen(users["kabir"], internal).status_code == 404
    assert seen(users["leena"], shared).status_code == 404
    remove(users, "nisha")
    assert seen(users["nisha"], shared).status_code in (403, 404)


# ---------------------------------------------------------------------------------------------- access
def test_becoming_an_invited_reviewer_hides_internal_items(env, users):
    bid = main_branch(env)
    mine = comment(users["nisha"], bid, "nisha internal question", internal=True)
    answer = reply(users["arjun"], mine, "SECRET-ANSWER")
    secret = comment(users["maya"], bid, "SECRET-MENTION", internal=True, mentions=[users["nisha"].id])
    open_one = comment(users["maya"], bid, "open mention", internal=False, mentions=[users["nisha"].id])
    assert set(notes(users["nisha"])) == {answer, secret, open_one}
    set_role(users, "nisha", "invited_reviewer")
    assert list(notes(users["nisha"])) == [open_one]
    text = users["nisha"].get(f"/api/cases/{A}").text
    for hidden in ("SECRET-ANSWER", "SECRET-MENTION", answer, secret):
        assert hidden not in text, hidden


def test_nothing_is_given_after_access_is_removed(env, users):
    comment(users["maya"], main_branch(env), "AFTER-REMOVAL-SECRET", mentions=[users["nisha"].id])
    assert len(for_you(users["nisha"])) == 1
    remove(users, "nisha")
    r = users["nisha"].get(f"/api/cases/{A}")
    assert r.status_code == 403 and "AFTER-REMOVAL-SECRET" not in r.text


def test_for_you_belongs_to_one_case(env, users):
    cid = comment(users["arjun"], main_branch(env), "case A only", mentions=[users["maya"].id])
    assert list(notes(users["maya"])) == [cid]
    assert for_you(users["maya"], R_) == []


# ---------------------------------------------------------------------------------------------- audit, upgrade
def test_reply_and_mention_text_never_reaches_the_audit_log(env, users, conn):
    bid = main_branch(env)
    parent = comment(users["arjun"], bid, "ZEBRA-MENTION-TEXT", mentions=[users["maya"].id])
    child = reply(users["nisha"], parent, "ZEBRA-REPLY-TEXT", mentions=[users["maya"].id])
    assert seen(users["maya"], child).status_code == 200
    log = json.dumps([dict(r) for r in conn.execute("SELECT * FROM audit_log")], ensure_ascii=False)
    assert "ZEBRA" not in log
    assert "ZEBRA" not in json.dumps(users["maya"].get(f"/api/cases/{A}").json()["activity"])


def test_older_database_gains_replies_and_for_you_at_server_start(env, users, tmp_path, monkeypatch):
    from test_firm_only_comments import old_copy, start_server      # the frozen older schema
    bid = main_branch(env)
    parent = comment(users["arjun"], bid, "written before the upgrade")
    old_path = tmp_path / "before-replies.db"
    old_copy(env.tmp / "workspace.db", old_path).close()
    monkeypatch.setenv("APP_DB_PATH", str(old_path))
    start_server()

    assert replies(users["maya"], bid, parent) == []
    assert for_you(users["maya"]) == []
    child = reply(users["nisha"], parent, "reply after upgrade", mentions=[users["maya"].id])
    assert list(notes(users["maya"])) == [child]
    assert list(notes(users["arjun"])) == [child]
    assert seen(users["maya"], child).status_code == 200

    start_server()                                   # a second start changes nothing
    assert [x["id"] for x in replies(users["maya"], bid, parent)] == [child]
    assert notes(users["maya"]) == {}
    assert list(notes(users["arjun"])) == [child]
    c = db.connect()
    try:
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        c.close()
