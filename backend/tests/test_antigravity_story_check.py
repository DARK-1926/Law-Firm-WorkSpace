"""Problems Antigravity found in the clause story and the instruction check. Each test failed before its fix.
(Written by the same author as the fixes, unlike test_clause_story.py and test_instruction_check.py.)"""
import pytest

from conftest import A
from helpers import edit, mkbranch
from test_clause_story import DATE, accept_ai, cap_of, change, entries, kinds, later, main_branch, open_review, save_version
from test_instruction_check import SELLER, add, insert, items, make_preview, of, one, preview_of
from helpers import block


def status(users, bid, cid):
    return [i["status"] for i in of(items(users["maya"], bid), cid)]


def test_the_invited_reviewer_does_not_get_the_instructions_from_the_case_page(env, users):
    add(users, "ZEBRA: the liability cap must be INR 3,000,000.")
    assert "ZEBRA" in users["arjun"].get(f"/api/cases/{A}").text
    r = users["kabir"].get(f"/api/cases/{A}")
    assert r.json()["context"] == [] and "ZEBRA" not in r.text


@pytest.mark.parametrize("text", [
    "Liability cap is 5 million USD.", "Liability cap is 5 million dollars.", "Liability cap is 5 million €.",
    "A liability cap of INR 5,000,000 is unacceptable.", "The liability cap must be less than INR 5,000,000.",
    "Increase the liability cap from INR 5,000,000.",
])
def test_an_instruction_we_cannot_read_safely_is_not_reported_as_matching(env, users, text):
    change(users["arjun"], main_branch(env), cap_of(users["arjun"], main_branch(env))["id"], "3,000,000", "5,000,000")
    cid = add(users, text)
    assert status(users, main_branch(env), cid) == ["not_checked"]


@pytest.mark.parametrize("sentence", [
    "The liability cap shall not be INR 3,000,000.", "No liability cap of INR 3,000,000 applies.",
    "The proposed liability cap is INR 3,000,000.",
])
def test_a_draft_that_denies_or_only_proposes_the_value_does_not_match(env, users, sentence):
    main = main_branch(env)
    b = block(users["maya"], main, SELLER)
    edit(users["arjun"], main, b["id"], sentence)
    cid = add(users, "The liability cap must be INR 3,000,000.")
    assert status(users, main, cid) == ["unclear"]


@pytest.mark.parametrize("sentence", ["Either party may end this agreement with a notice period of 30 to 60 days.",
                                      "Either party may end this agreement with 1.5 months' notice."])
def test_a_range_or_a_decimal_notice_period_is_unclear(env, users, sentence):
    main = main_branch(env)
    insert(users["arjun"], main, sentence)
    cid = add(users, "Use a notice period of 60 days." if "60" in sentence else "Use a notice period of 5 months.")
    assert status(users, main, cid) == ["unclear"]


def test_an_unsettled_conflict_in_a_review_never_counts_as_matching(env, users):
    main = main_branch(env)
    cid = add(users, "The liability cap must be INR 5,000,000.")
    side = mkbranch(users["arjun"], env, "side")
    b = cap_of(users["arjun"], side)
    change(users["arjun"], side, b["id"], "3,000,000", "9,000,000")
    change(users["nisha"], main, b["id"], "3,000,000", "5,000,000")       # the preview holds this side until someone chooses
    rid = open_review(env, users, side, "Unsettled")
    assert make_preview(users, rid)["conflicts"]
    [item] = of(preview_of(users["maya"], rid)["instruction_check"], cid)
    assert item["status"] == "unclear"


def test_a_huge_amount_does_not_break_the_check(env, users):
    add(users, "The liability cap is INR " + "9" * 400 + ".")
    assert users["maya"].get(f"/api/branches/{main_branch(env)}/instruction-check").status_code == 200


def test_keeping_the_current_wording_does_not_relabel_an_earlier_change(env, users):
    main = main_branch(env)
    b = cap_of(users["arjun"], main)
    later()
    edit(users["arjun"], main, b["id"], b["markup"].replace("3,000,000", "4,000,000"), base=b["markup"])
    res = edit(users["nisha"], main, b["id"], b["markup"].replace("3,000,000", "5,000,000"), base=b["markup"])
    [conflict] = res["conflicts"]
    assert users["maya"].post(f"/api/conflicts/{conflict}/resolve", {"choice": "current"}).status_code == 200
    assert kinds(entries(users["maya"], main, b["id"])) == ["imported", "edited"]


def test_a_saved_note_explains_only_its_writers_own_unsaved_change(env, users):
    main = main_branch(env)
    cap, date = cap_of(users["arjun"], main), block(users["arjun"], main, DATE)
    later()
    change(users["arjun"], main, cap["id"], "3,000,000", "4,000,000")
    later()
    change(users["nisha"], main, date["id"], "15 June", "1 July")
    save_version(users["nisha"], main, "NISHA-DATE-NOTE")                     # about the date, not about Arjun's cap
    assert entries(users["maya"], main, cap["id"])[-1]["reason"] == []
    save_version(users["arjun"], main, "Cap agreed")
    change(users["arjun"], main, date["id"], "1 July", "2 July")
    save_version(users["arjun"], main, "SECOND-NOTE")                         # the cap has not changed since the last one
    assert entries(users["maya"], main, cap["id"])[-1]["reason"] == ["Cap agreed"]


def test_a_saved_version_ends_the_sitting(env, users):
    main = main_branch(env)
    cap = cap_of(users["arjun"], main)
    later()
    change(users["arjun"], main, cap["id"], "3,000,000", "4,000,000")
    save_version(users["arjun"], main, "Raised to 40 lakh")
    later(2)
    change(users["arjun"], main, cap["id"], "4,000,000", "9,000,000")
    es = entries(users["maya"], main, cap["id"])
    assert kinds(es) == ["imported", "edited", "edited"]
    assert [e["reason"] for e in es] == [[], ["Raised to 40 lakh"], []]
