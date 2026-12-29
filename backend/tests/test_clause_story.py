"""Clause story (GET /api/branches/{bid}/blocks/{block_id}/story): written from the SPEC, before the feature exists.

Only the public API is used, apart from the audit-log / revision counts in the read-only test.
A missing route also answers 404, so every test that expects a 404 first proves that the route answers 200.
"""
import pytest

from app import clock, db
from app.blocks import plain
from conftest import A
from helpers import block, edit, head, mkbranch, new_op

SELLER = "The Seller"
DATE = "This agreement takes effect"
CONF = "Each party shall protect"
CAP0 = "INR 3,000,000"


# ---------------------------------------------------------------------------------------------- helpers
def main_branch(env):
    return env.ids["agreement_doc"][1]


def later(minutes=11):
    """Past the 10 minute grouping window unless a test asks for less."""
    clock.advance(minutes * 60)


def name_of(u):
    return u.get("/api/me").json()["user"]["name"]


def story_url(bid, block_id):
    return f"/api/branches/{bid}/blocks/{block_id}/story"


def story(u, bid, block_id):
    r = u.get(story_url(bid, block_id))
    assert r.status_code == 200, f"story route: {r.status_code} {r.text}"
    return r.json()


def entries(u, bid, block_id):
    return story(u, bid, block_id)["entries"]


def kinds(es):
    return [e["kind"] for e in es]


def cap_of(u, bid):
    return block(u, bid, SELLER)


def change(u, bid, block_id, old, new):
    """Replace words in one paragraph."""
    markup = next(b["markup"] for b in head(u, bid)["blocks"] if b["id"] == block_id)
    assert old in markup, (old, markup)
    return edit(u, bid, block_id, markup.replace(old, new))


def op(u, bid, **kw):
    r = u.post(f"/api/branches/{bid}/ops", {"op": new_op(**kw)})
    assert r.status_code == 200, r.text
    return r.json()


def save_version(u, bid, note):
    r = u.post(f"/api/branches/{bid}/versions", {"note": note})
    assert r.status_code == 200, r.text


def history(u, bid):
    return u.get(f"/api/branches/{bid}/history").json()


def restore(u, bid, revision_id):
    r = u.post(f"/api/branches/{bid}/restore", {"revision_id": revision_id})
    assert r.status_code == 200, r.text


def open_review(env, users, source, title, who="nisha", target=None):
    r = users[who].post("/api/reviews", {"source_branch_id": source, "target_branch_id": target or main_branch(env), "title": title})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    assert users[who].post(f"/api/reviews/{rid}/submit").status_code == 200
    return rid


def apply_review(users, rid, resolve=None, applied_by="arjun"):
    """Preview, (resolve every conflict), approve by Maya, merge. `resolve` = (choice, reason)."""
    pv = users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": {}})
    assert pv.status_code == 200, pv.text
    pv = pv.json()
    if pv["conflicts"]:
        assert resolve, pv["conflicts"]
        res = {c["block_id"]: {"choice": resolve[0], "reason": resolve[1]} for c in pv["conflicts"]}
        pv = users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": res}).json()
    r = users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]})
    assert r.status_code == 200, r.text
    r = users[applied_by].post(f"/api/reviews/{rid}/merge")
    assert r.status_code == 200, r.text


def accept_ai(users, bid, instruction, who="arjun"):
    u = users[who]
    b = cap_of(u, bid)
    end = plain(b["markup"]).index(". ") + 1
    r = u.post(f"/api/branches/{bid}/ai", {"block_id": b["id"], "start": 0, "end": end, "instruction": instruction, "demo_mode": "NORMAL"})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    u.post(f"/api/ai/{rid}/demo-deliver")
    r = u.post(f"/api/ai/{rid}/accept")
    assert r.status_code == 200, r.text
    return b["id"]


# ---------------------------------------------------------------------------------------------- basics
def test_untouched_paragraph_has_one_imported_entry(env, users):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    got = story(users["maya"], main, b["id"])
    assert got["block_id"] == b["id"]
    assert got["text"] == plain(b["markup"])
    assert got["comments"] == []
    [e] = got["entries"]
    assert (e["kind"], e["by"], e["copy"], e["before"], e["after"]) == ("imported", name_of(users["arjun"]), "main", None, plain(b["markup"]))
    assert e["reason"] == [] and e["direct"] is False and e["review"] is None
    assert isinstance(e["at"], (int, float))


def test_direct_edit_of_the_official_copy_is_marked_direct_and_has_no_autosave_reason(env, users):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    later()
    change(users["nisha"], main, b["id"], "3,000,000", "4,000,000")
    got = story(users["maya"], main, b["id"])
    assert "INR 4,000,000" in got["text"]
    imported, e = got["entries"]
    assert (e["kind"], e["by"], e["copy"], e["direct"], e["review"]) == ("edited", name_of(users["nisha"]), "main", True, None)
    assert CAP0 in e["before"] and "INR 4,000,000" in e["after"] and e["after"] == got["text"]
    assert e["reason"] == [], "an automatic autosave note is not a reason"
    assert imported["at"] < e["at"]


def test_work_on_a_side_copy_is_not_direct_and_stays_on_that_copy(env, users):
    main = main_branch(env)
    side = mkbranch(users["arjun"], env, "side")
    b = cap_of(users["arjun"], side)
    later()
    change(users["arjun"], side, b["id"], "3,000,000", "4,000,000")
    later()
    restore(users["arjun"], side, env.ids["agreement_doc"][2])
    later()
    change(users["maya"], main, b["id"], "3,000,000", "9,000,000")

    es = entries(users["maya"], side, b["id"])
    assert kinds(es) == ["imported", "edited", "restored"], "later work on main is not part of this copy's history"
    assert [e["copy"] for e in es] == ["main", "side", "side"]
    assert [e["direct"] for e in es] == [False, False, False]
    on_main = entries(users["maya"], main, b["id"])
    assert kinds(on_main) == ["imported", "edited"] and "9,000,000" in on_main[1]["after"]


def test_inserted_and_removed_paragraphs(env, users):
    main = main_branch(env)
    conf = block(users["arjun"], main, CONF)
    later()
    op(users["arjun"], main, inserts=[{"block": {"id": "b_added_1", "type": "paragraph", "level": 0, "markup": "A brand new clause."}, "after_id": conf["id"]}])
    op(users["arjun"], main, deletes=[{"block_id": conf["id"], "base": conf["markup"]}])

    [added] = entries(users["maya"], main, "b_added_1")
    assert (added["kind"], added["before"], added["after"]) == ("edited", None, "A brand new clause.")

    gone = story(users["maya"], main, conf["id"])
    assert gone["text"] is None
    assert kinds(gone["entries"]) == ["imported", "edited"]
    last = gone["entries"][-1]
    assert last["after"] is None and last["before"] == plain(conf["markup"]) and last["direct"] is True


def test_block_that_never_existed_in_this_copys_history_is_not_found(env, users):
    main = main_branch(env)
    side = mkbranch(users["arjun"], env, "side")
    conf = block(users["arjun"], side, CONF)
    op(users["arjun"], side, inserts=[{"block": {"id": "b_side_only", "type": "paragraph", "level": 0, "markup": "Only on the side copy."}, "after_id": conf["id"]}])
    other_document = head(users["arjun"], env.ids["note_doc"][1])["blocks"][0]["id"]

    assert story(users["maya"], side, "b_side_only")["text"] == "Only on the side copy."
    for missing in ("b_side_only", "b_no_such_block", other_document):
        r = users["maya"].get(story_url(main, missing))
        assert r.status_code == 404, (missing, r.text)
        assert "Only on the side copy." not in r.text


# ---------------------------------------------------------------------------------------------- what counts
def test_moves_and_saves_that_leave_the_paragraph_alone_give_no_entry(env, users):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    last = head(users["arjun"], main)["blocks"][-1]["id"]
    later()
    op(users["arjun"], main, moves=[{"block_id": b["id"], "after_id": last}])
    save_version(users["arjun"], main, "Moved the cap to the end")
    later()
    change(users["nisha"], main, block(users["nisha"], main, DATE)["id"], "15 June", "1 July")
    later()
    restore(users["maya"], main, history(users["maya"], main)[1]["id"])     # changes only the date paragraph back
    assert head(users["maya"], main)["blocks"][-1]["id"] == b["id"], "the move is still in place"
    assert kinds(entries(users["maya"], main, b["id"])) == ["imported"]


@pytest.mark.parametrize("what", ["bold", "italic", "type", "heading_level"])
def test_formatting_type_and_level_changes_give_an_entry(env, users, what):
    main = main_branch(env)
    b = block(users["arjun"], main, "2. Liability" if what == "heading_level" else SELLER)
    later()
    if what == "bold":
        change(users["arjun"], main, b["id"], SELLER, f"<b>{SELLER}</b>")
    elif what == "italic":
        change(users["arjun"], main, b["id"], SELLER, f"<i>{SELLER}</i>")
    elif what == "type":
        op(users["arjun"], main, retypes=[{"block_id": b["id"], "type": "bullet", "level": 0}])
    else:
        op(users["arjun"], main, retypes=[{"block_id": b["id"], "type": "heading", "level": 3}])
    es = entries(users["maya"], main, b["id"])
    assert kinds(es) == ["imported", "edited"]
    assert es[1]["before"] == es[1]["after"] == plain(b["markup"]), "before and after are plain text"


# ---------------------------------------------------------------------------------------------- grouping
def test_edits_each_within_ten_minutes_of_the_one_before_are_one_entry(env, users):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    later()
    change(users["arjun"], main, b["id"], "3,000,000", "4,000,000")
    later(9)
    change(users["arjun"], main, block(users["arjun"], main, DATE)["id"], "15 June", "1 July")     # another paragraph does not split the group
    change(users["arjun"], main, b["id"], "4,000,000", "5,000,000")
    later(9)                                                                                     # 18 minutes after the first
    before_last = clock.now()
    change(users["arjun"], main, b["id"], "5,000,000", "6,000,000")
    es = entries(users["maya"], main, b["id"])
    assert kinds(es) == ["imported", "edited"]
    assert CAP0 in es[1]["before"] and "INR 6,000,000" in es[1]["after"]
    assert es[1]["at"] >= before_last, "the time of the last edit"


@pytest.mark.parametrize("split", ["long_gap", "other_person", "restore"])
def test_grouping_is_broken_by_a_gap_another_person_or_another_entry(env, users, split):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    later()
    change(users["arjun"], main, b["id"], "3,000,000", "4,000,000")
    later(11 if split == "long_gap" else 1)
    if split == "other_person":
        change(users["nisha"], main, b["id"], "4,000,000", "4,500,000")
    if split == "restore":
        restore(users["arjun"], main, env.ids["agreement_doc"][2])
    later(1)
    cap_now = cap_of(users["arjun"], main)["markup"]
    edit(users["arjun"], main, b["id"], cap_now.replace("negotiation", "discussion"))
    es = entries(users["maya"], main, b["id"])
    between = {"long_gap": [], "other_person": ["edited"], "restore": ["restored"]}[split]
    assert kinds(es) == ["imported", "edited", *between, "edited"]
    assert [e["at"] for e in es] == sorted(e["at"] for e in es), "oldest first"
    assert es[-1]["before"] == es[-2]["after"]


def test_the_same_person_on_two_copies_is_not_grouped(env, users):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    later()
    change(users["arjun"], main, b["id"], "3,000,000", "4,000,000")
    side = mkbranch(users["arjun"], env, "side")
    later(1)
    change(users["arjun"], side, b["id"], "4,000,000", "5,000,000")
    es = entries(users["maya"], side, b["id"])
    assert [(e["kind"], e["copy"]) for e in es] == [("imported", "main"), ("edited", "main"), ("edited", "side")]
    assert [e["direct"] for e in es] == [False, True, False]


@pytest.mark.parametrize("what", ["words", "bold"])
def test_a_group_with_no_net_change_gives_no_entry(env, users, what):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    new = b["markup"].replace("3,000,000", "4,000,000") if what == "words" else b["markup"].replace(SELLER, f"<b>{SELLER}</b>")
    later()
    edit(users["arjun"], main, b["id"], new)
    later(2)
    edit(users["arjun"], main, b["id"], b["markup"])
    assert kinds(entries(users["maya"], main, b["id"])) == ["imported"]


# ---------------------------------------------------------------------------------------------- reasons
def test_a_saved_version_note_explains_the_change_before_it(env, users):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    later()
    change(users["arjun"], main, b["id"], "3,000,000", "4,000,000")
    change(users["arjun"], main, block(users["arjun"], main, DATE)["id"], "15 June", "1 July")
    save_version(users["arjun"], main, "Client asked for a higher cap")
    later()
    change(users["nisha"], main, b["id"], "4,000,000", "5,000,000")
    save_version(users["nisha"], main, "Seller counter offer")
    es = entries(users["maya"], main, b["id"])
    assert kinds(es) == ["imported", "edited", "edited"], "saving a version is not an entry of its own"
    assert [e["reason"] for e in es] == [[], ["Client asked for a higher cap"], ["Seller counter offer"]]


def test_a_note_saved_on_another_copy_is_not_a_reason(env, users):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    later()
    change(users["arjun"], main, b["id"], "3,000,000", "4,000,000")
    side = mkbranch(users["arjun"], env, "side")
    save_version(users["arjun"], side, "SIDE-COPY-NOTE")
    for copy in (main, side):
        assert [e["reason"] for e in entries(users["maya"], copy, b["id"])] == [[], []]


def test_restore_gives_a_restored_entry_with_its_saved_note(env, users):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    later()
    change(users["arjun"], main, b["id"], "3,000,000", "4,000,000")
    later()
    restore(users["maya"], main, env.ids["agreement_doc"][2])
    note = history(users["maya"], main)[0]["note"]
    es = entries(users["maya"], main, b["id"])
    assert kinds(es) == ["imported", "edited", "restored"]
    e = es[-1]
    assert (e["by"], e["copy"], e["direct"], e["review"]) == (name_of(users["maya"]), "main", True, None)
    assert "INR 4,000,000" in e["before"] and CAP0 in e["after"]
    assert e["reason"] == [note]


def test_resolving_an_editing_conflict_gives_a_conflict_resolved_entry(env, users):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    later()
    edit(users["arjun"], main, b["id"], b["markup"].replace("3,000,000", "4,000,000"), base=b["markup"])
    later(1)
    res = edit(users["nisha"], main, b["id"], b["markup"].replace("3,000,000", "5,000,000"), base=b["markup"])
    [conflict] = res["conflicts"]
    later(1)
    r = users["maya"].post(f"/api/conflicts/{conflict}/resolve", {"choice": "incoming"})
    assert r.status_code == 200, r.text
    note = history(users["maya"], main)[0]["note"]
    es = entries(users["maya"], main, b["id"])
    assert kinds(es) == ["imported", "edited", "conflict_resolved"], "the refused save is not an entry"
    e = es[-1]
    assert e["by"] == name_of(users["maya"]) and e["copy"] == "main"
    assert "INR 4,000,000" in e["before"] and "INR 5,000,000" in e["after"]
    assert e["reason"] == [note]


def test_ai_entry_gives_the_instruction_to_firm_members_only(env, users):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    later()
    accept_ai(users, main, "ZEBRA-INSTRUCTION make it clearer")
    es = entries(users["maya"], main, b["id"])
    assert kinds(es) == ["imported", "ai"]
    e = es[-1]
    assert (e["by"], e["copy"], e["direct"]) == (name_of(users["arjun"]), "main", True)
    assert e["before"] != e["after"] and e["reason"] == ["ZEBRA-INSTRUCTION make it clearer"]
    assert entries(users["nisha"], main, b["id"])[-1]["reason"] == e["reason"]

    r = users["kabir"].get(story_url(main, b["id"]))
    assert r.status_code == 200 and "ZEBRA" not in r.text, r.text
    theirs = r.json()["entries"]
    assert kinds(theirs) == ["imported", "ai"] and theirs[-1]["reason"] == []


def test_ai_instruction_stays_hidden_from_the_reviewer_after_the_copy_is_merged(env, users):
    main = main_branch(env)
    side = mkbranch(users["arjun"], env, "side")
    later()
    block_id = accept_ai(users, side, "ZEBRA-INSTRUCTION make it clearer")
    later()
    apply_review(users, open_review(env, users, side, "AI wording", who="arjun"))
    es = entries(users["maya"], main, block_id)
    assert kinds(es) == ["imported", "ai", "approved"]
    assert es[1]["copy"] == "side" and es[1]["direct"] is False and es[1]["reason"] == ["ZEBRA-INSTRUCTION make it clearer"]
    r = users["kabir"].get(story_url(main, block_id))
    assert r.status_code == 200 and "ZEBRA" not in r.text, r.text


# ---------------------------------------------------------------------------------------------- reviews
def test_applied_review_shows_who_wrote_the_words_and_who_approved_them(env, users):
    main = main_branch(env)
    draft = mkbranch(users["nisha"], env, "nisha-draft")
    b = cap_of(users["nisha"], draft)
    later()
    change(users["nisha"], draft, b["id"], "3,000,000", "4,000,000")
    later()
    rid = open_review(env, users, draft, "Raise the cap")
    apply_review(users, rid, applied_by="arjun")

    es = entries(users["maya"], main, b["id"])
    assert kinds(es) == ["imported", "edited", "approved"]
    wrote, ok = es[1], es[2]
    assert (wrote["by"], wrote["copy"], wrote["direct"], wrote["review"]) == (name_of(users["nisha"]), "nisha-draft", False, None)
    assert (ok["by"], ok["copy"], ok["direct"]) == (name_of(users["maya"]), "main", False)
    assert CAP0 in ok["before"] and "INR 4,000,000" in ok["after"]
    assert ok["review"] == {"id": rid, "title": "Raise the cap", "asked_by": name_of(users["nisha"]),
                            "approved_by": name_of(users["maya"]), "applied_by": name_of(users["arjun"]), "reason": ""}
    assert ok["reason"] == ["Raise the cap"]
    assert [e["at"] for e in es] == sorted(e["at"] for e in es)


@pytest.mark.parametrize("choice", ["ours", "theirs"])
def test_a_conflict_in_a_review_is_recorded_whichever_wording_was_kept(env, users, choice):
    main = main_branch(env)
    draft = mkbranch(users["nisha"], env, "nisha-draft")
    b = cap_of(users["nisha"], draft)
    later()
    change(users["nisha"], draft, b["id"], "3,000,000", "5,000,000")
    later()
    change(users["arjun"], main, b["id"], "3,000,000", "4,000,000")
    later()
    rid = open_review(env, users, draft, "Cap dispute")
    apply_review(users, rid, resolve=(choice, "Client instruction of 19 June"))

    es = entries(users["maya"], main, b["id"])
    assert kinds(es)[0] == "imported" and kinds(es)[-1] == "approved"
    assert sorted((e["kind"], e["copy"]) for e in es[1:-1]) == [("edited", "main"), ("edited", "nisha-draft")], "both parents are history"
    ok = es[-1]
    assert "INR 4,000,000" in ok["before"]
    assert ("INR 4,000,000" if choice == "ours" else "INR 5,000,000") in ok["after"]
    if choice == "ours":
        assert ok["before"] == ok["after"]
    assert ok["review"]["id"] == rid and ok["review"]["reason"] == "Client instruction of 19 June"
    assert sorted(ok["reason"]) == sorted(["Cap dispute", "Client instruction of 19 June"])


def test_review_gives_no_entry_to_paragraphs_it_did_not_change(env, users):
    main = main_branch(env)
    draft = mkbranch(users["nisha"], env, "nisha-draft")
    conf = block(users["nisha"], draft, CONF)
    later()
    change(users["nisha"], draft, cap_of(users["nisha"], draft)["id"], "3,000,000", "4,000,000")
    date = block(users["arjun"], main, DATE)
    change(users["arjun"], main, date["id"], "15 June", "1 July")          # only the official copy changes this one
    later()
    apply_review(users, open_review(env, users, draft, "Cap only"))

    es = entries(users["maya"], main, date["id"])
    assert kinds(es) == ["imported", "edited"], "no approved entry and no phantom change from the older copy"
    assert es[1]["direct"] is True and "1 July" in es[1]["after"]
    assert kinds(entries(users["maya"], main, conf["id"])) == ["imported"]


def test_two_review_rounds_add_each_step_once(env, users):
    main = main_branch(env)
    draft = mkbranch(users["nisha"], env, "nisha-draft")
    b = cap_of(users["nisha"], draft)
    for old, new, title in (("3,000,000", "4,000,000", "Round one"), ("4,000,000", "5,000,000", "Round two")):
        later()
        change(users["nisha"], draft, b["id"], old, new)
        later()
        apply_review(users, open_review(env, users, draft, title))
    es = entries(users["maya"], main, b["id"])
    assert kinds(es) == ["imported", "edited", "approved", "edited", "approved"]
    assert [e["review"]["title"] for e in es if e["kind"] == "approved"] == ["Round one", "Round two"]
    assert "INR 4,000,000" in es[4]["before"] and "INR 5,000,000" in es[4]["after"]


def test_paragraph_added_through_a_review(env, users):
    main = main_branch(env)
    draft = mkbranch(users["nisha"], env, "nisha-draft")
    conf = block(users["nisha"], draft, CONF)
    later()
    op(users["nisha"], draft, inserts=[{"block": {"id": "b_added_2", "type": "paragraph", "level": 0, "markup": "Notices are sent by email."}, "after_id": conf["id"]}])
    later()
    apply_review(users, open_review(env, users, draft, "Add notices"))
    es = entries(users["maya"], main, "b_added_2")
    assert [(e["kind"], e["copy"], e["before"], e["after"]) for e in es] == [
        ("edited", "nisha-draft", None, "Notices are sent by email."), ("approved", "main", None, "Notices are sent by email.")]


# ---------------------------------------------------------------------------------------------- comments, access
def test_comments_are_those_of_this_paragraph_as_this_user_sees_them(env, users):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    elsewhere = block(users["arjun"], main, CONF)

    def post(who, block_id, body, **extra):
        r = users[who].post(f"/api/branches/{main}/comments", {"block_id": block_id, "body": body, **extra})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    internal = post("arjun", b["id"], "SECRET-COMMENT", internal=True)
    shared = post("arjun", b["id"], "SHARED-COMMENT", internal=False)
    post("arjun", elsewhere["id"], "OTHER-PARAGRAPH", internal=False)
    for parent, body in ((internal, "SECRET-REPLY"), (shared, "SHARED-REPLY")):
        clock.advance(2)
        assert users["nisha"].post(f"/api/comments/{parent}/replies", {"body": body}).status_code == 200

    for who in ("maya", "kabir"):
        listed = [c for c in head(users[who], main)["comments"] if c["block_id"] == b["id"]]
        assert story(users[who], main, b["id"])["comments"] == listed, who
    firm = story(users["maya"], main, b["id"])["comments"]
    assert {c["id"] for c in firm} == {internal, shared}
    assert all(len(c["replies"]) == 1 for c in firm)
    text = users["kabir"].get(story_url(main, b["id"])).text
    assert "SHARED-REPLY" in text
    for hidden in ("SECRET-COMMENT", "SECRET-REPLY", internal, "OTHER-PARAGRAPH"):
        assert hidden not in text, hidden


def test_only_people_who_may_read_the_copy_get_the_story(env, users):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    for who in ("maya", "arjun", "nisha", "kabir"):
        assert story(users[who], main, b["id"])["entries"], who

    r = users["leena"].get(story_url(main, b["id"]))
    assert r.status_code == 404 and SELLER not in r.text, r.text

    assert users["maya"].delete(f"/api/cases/{A}/members/{users['nisha'].id}").status_code == 200
    r = users["nisha"].get(story_url(main, b["id"]))
    assert r.status_code == 403 and SELLER not in r.text, r.text


def test_reading_a_story_writes_nothing(env, users, conn):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    later()
    change(users["arjun"], main, b["id"], "3,000,000", "4,000,000")

    def counts():
        return tuple(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("audit_log", "revisions", "idempotency_keys"))

    before = counts()
    first = story(users["maya"], main, b["id"])
    assert story(users["maya"], main, b["id"]) == first
    story(users["kabir"], main, b["id"])
    assert counts() == before
