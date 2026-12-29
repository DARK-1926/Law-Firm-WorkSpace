"""Client instruction check (GET /api/branches/{bid}/instruction-check and the review preview):
written from the SPEC, before the feature exists.

The seeded case already has two instructions with no checkable value, so items are picked by instruction id.
The seeded draft states a liability cap of INR 3,000,000, takes effect on 15 June 2027 and has no notice period.
A missing route also answers 404, so every test that expects a 404 first proves that the route answers 200.
"""
import pytest

from app import findings
from conftest import A, R_
from helpers import block, edit, head, mkbranch, new_op

SELLER = "The Seller"
DATE = "This agreement takes effect"
CONF = "Each party shall protect"
NOTICE_30 = "Either party may end this agreement with 30 days notice."


# ---------------------------------------------------------------------------------------------- helpers
def main_branch(env):
    return env.ids["agreement_doc"][1]


def add(users, text, source="client email", case=A):
    r = users["maya"].post(f"/api/cases/{case}/context", {"text": text, "source": source})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def url(bid):
    return f"/api/branches/{bid}/instruction-check"


def items(u, bid):
    r = u.get(url(bid))
    assert r.status_code == 200, f"instruction-check route: {r.status_code} {r.text}"
    return r.json()["items"]


def of(found_items, cid):
    return [i for i in found_items if i["instruction_id"] == cid]


def one(u, bid, cid):
    got = of(items(u, bid), cid)
    assert len(got) == 1, got
    return got[0]


def change(u, bid, startswith, old, new):
    b = block(u, bid, startswith)
    assert old in b["markup"], (old, b["markup"])
    edit(u, bid, b["id"], b["markup"].replace(old, new))
    return b["id"]


def insert(u, bid, markup, block_id="b_check_1"):
    after = block(u, bid, CONF)["id"]
    r = u.post(f"/api/branches/{bid}/ops", {"op": new_op(inserts=[{"block": {"id": block_id, "type": "paragraph", "level": 0, "markup": markup}, "after_id": after}])})
    assert r.status_code == 200, r.text
    return block_id


def open_review(env, users, source, title="Check the instructions"):
    r = users["arjun"].post("/api/reviews", {"source_branch_id": source, "target_branch_id": main_branch(env), "title": title})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    assert users["arjun"].post(f"/api/reviews/{rid}/submit").status_code == 200
    return rid


def make_preview(users, rid, resolutions=None):
    r = users["arjun"].post(f"/api/reviews/{rid}/preview", {"resolutions": resolutions or {}})
    assert r.status_code == 200, r.text
    return r.json()


def preview_of(u, rid):
    r = u.get(f"/api/reviews/{rid}")
    assert r.status_code == 200, r.text
    pv = r.json()["preview"]
    assert "instruction_check" in pv, "the review preview has no instruction_check"
    return pv


# ---------------------------------------------------------------------------------------------- one value
def test_instructions_without_a_value_are_listed_as_not_checked(env, users):
    seeded = users["maya"].get(f"/api/cases/{A}").json()["context"]
    assert len(seeded) == 2
    got = items(users["maya"], main_branch(env))
    for c in seeded:
        [item] = of(got, c["id"])
        assert item == {"instruction_id": c["id"], "instruction": c["text"], "source": c["source"],
                        "kind": None, "status": "not_checked", "asked": None, "found": []}


def test_same_value_in_another_form_matches(env, users):
    cid = add(users, "The liability cap must be INR 30 lakh.", "term sheet, 19 June")
    item = one(users["maya"], main_branch(env), cid)
    assert (item["instruction"], item["source"]) == ("The liability cap must be INR 30 lakh.", "term sheet, 19 June")
    assert (item["kind"], item["status"], item["asked"]) == ("liability_cap", "matches", "INR 30 lakh")


def test_a_different_value_is_reported_with_the_paragraph_that_states_it(env, users):
    main = main_branch(env)
    cid = add(users, "The liability cap should be INR 4,000,000.")
    cap = block(users["maya"], main, SELLER)["id"]
    item = one(users["maya"], main, cid)
    assert (item["kind"], item["status"], item["asked"]) == ("liability_cap", "differs", "INR 4,000,000")
    assert item["found"] == [{"value": "INR 3,000,000", "block_id": cap}]


def test_a_value_the_draft_does_not_state_is_not_found(env, users):
    cid = add(users, "Use a notice period of 30 days.")
    item = one(users["maya"], main_branch(env), cid)
    assert (item["kind"], item["status"], item["asked"], item["found"]) == ("notice_period", "not_found", "30 days", [])


@pytest.mark.parametrize("written,status", [("2027-06-15", "matches"), ("June 15, 2027", "matches"), ("1 July 2027", "differs")])
def test_dates_are_compared_by_value(env, users, written, status):
    main = main_branch(env)
    cid = add(users, f"The agreement takes effect on {written}.")
    date = block(users["maya"], main, DATE)["id"]
    item = one(users["maya"], main, cid)
    assert (item["kind"], item["status"], item["asked"]) == ("effective_date", status, written)
    if status == "differs":
        assert item["found"] == [{"value": "15 June 2027", "block_id": date}]


@pytest.mark.parametrize("amount,status", [("30 lakh", "matches"), ("0.3 crore", "matches"), ("3 million", "matches"), ("40 lakh", "differs")])
def test_an_instruction_may_leave_out_the_currency_after_lakh_crore_million(env, users, amount, status):
    cid = add(users, f"We want a liability cap of {amount}.")
    item = one(users["maya"], main_branch(env), cid)
    assert (item["kind"], item["status"]) == ("liability_cap", status)
    assert amount in item["asked"]


def test_the_draft_still_needs_a_currency(env, users):
    main = main_branch(env)
    cid = add(users, "The liability cap must be INR 30 lakh.")
    change(users["arjun"], main, SELLER, "INR 3,000,000", "30 lakh")
    item = one(users["maya"], main, cid)
    assert (item["status"], item["found"]) == ("not_found", [])
    blocks = [{"id": "x", "type": "paragraph", "level": 0, "markup": "The liability cap is 30 lakh."}]
    assert findings.extract_from_blocks(blocks) == [], "the review table's extractor must not change"


@pytest.mark.parametrize("text", [
    "Please cap it at INR 4,000,000.",                 # no word "liability"
    "Give the seller 30 days.",                        # no word "notice"
    "Please close on 1 July 2027.",                    # not said to be the effective date
    "We want a liability cap of 4000000.",             # a bare number, no currency and no lakh/crore/million
])
def test_an_instruction_without_a_readable_value_is_not_checked(env, users, text):
    cid = add(users, text)
    item = one(users["maya"], main_branch(env), cid)
    assert (item["kind"], item["status"], item["asked"], item["found"]) == (None, "not_checked", None, [])


# ---------------------------------------------------------------------------------------------- what the words mean
@pytest.mark.parametrize("text", [
    "Do not accept a liability cap of INR 4,000,000.",
    "Never agree to a liability cap of INR 4,000,000.",
    "Avoid a liability cap of INR 4,000,000.",
    "Reject any liability cap of INR 4,000,000.",
    "Agree to no liability cap of INR 4,000,000 or more.",
])
def test_a_negated_instruction_is_not_checked(env, users, text):
    cid = add(users, text)
    assert one(users["maya"], main_branch(env), cid)["status"] == "not_checked"


@pytest.mark.parametrize("phrase", ["must not exceed", "must be not more than", "must be not less than"])
def test_limit_phrases_are_not_negations(env, users, phrase):
    main = main_branch(env)
    same = add(users, f"The liability cap {phrase} INR 3,000,000.")
    other = add(users, f"The liability cap {phrase} INR 2,000,000.")
    assert one(users["maya"], main, same)["status"] == "matches"
    assert one(users["maya"], main, other)["status"] == "differs"


@pytest.mark.parametrize("text", [
    "The proposed liability cap is INR 4,000,000.",
    "The liability cap may be INR 4,000,000 or INR 5,000,000.",
])
def test_a_proposed_or_unclear_instruction_is_not_checked(env, users, text):
    cid = add(users, text)
    assert one(users["maya"], main_branch(env), cid)["status"] == "not_checked"


def test_one_item_for_each_value_in_an_instruction(env, users):
    cid = add(users, "The liability cap is INR 3,000,000. Give a notice period of 30 days. The agreement takes effect on 1 July 2027.")
    got = of(items(users["maya"], main_branch(env)), cid)
    assert sorted((i["kind"], i["status"], i["asked"]) for i in got) == [
        ("effective_date", "differs", "1 July 2027"),
        ("liability_cap", "matches", "INR 3,000,000"),
        ("notice_period", "not_found", "30 days"),
    ]


@pytest.mark.parametrize("kind,paragraph,old,new,instruction", [
    ("liability_cap", SELLER, "INR 3,000,000", "INR 3,000,000 or INR 4,000,000", "The liability cap must be INR 3,000,000."),
    ("effective_date", DATE, "15 June 2027", "15 June 2027 or 1 July 2027", "The agreement takes effect on 15 June 2027."),
])
def test_a_sentence_with_several_values_is_unclear(env, users, kind, paragraph, old, new, instruction):
    main = main_branch(env)
    cid = add(users, instruction)
    change(users["arjun"], main, paragraph, old, new)
    item = one(users["maya"], main, cid)
    assert (item["kind"], item["status"]) == (kind, "unclear")


@pytest.mark.parametrize("second,status", [("INR 30 lakh", "matches"), ("INR 5,000,000", "differs")])
def test_every_value_in_the_draft_counts(env, users, second, status):
    main = main_branch(env)
    cid = add(users, "The liability cap must be INR 3,000,000.")
    cap = block(users["maya"], main, SELLER)["id"]
    extra = insert(users["arjun"], main, f"The liability of the Buyer is limited to {second}.")
    item = one(users["maya"], main, cid)
    assert item["status"] == status
    if status == "differs":
        got = {(f["value"], f["block_id"]) for f in item["found"]}
        assert (second, extra) in got
        assert got <= {(second, extra), ("INR 3,000,000", cap)}


@pytest.mark.parametrize("wanted,status", [("30 days", "matches"), ("45 days", "differs")])
def test_notice_periods(env, users, wanted, status):
    main = main_branch(env)
    cid = add(users, f"Use a notice period of {wanted}.")
    para = insert(users["arjun"], main, "Either party may end this agreement by giving thirty (30) days' notice.")
    item = one(users["maya"], main, cid)
    assert (item["kind"], item["status"], item["asked"]) == ("notice_period", status, wanted)
    if status == "differs":
        assert [f["block_id"] for f in item["found"]] == [para] and "30" in item["found"][0]["value"]


def test_a_notice_period_that_is_not_agreed_differs_from_a_draft_that_states_one(env, users):
    main = main_branch(env)
    cid = add(users, "The notice period is not yet agreed.")
    before = one(users["maya"], main, cid)
    assert (before["kind"], before["asked"]) == ("notice_period", "not agreed")
    assert before["status"] != "differs"
    para = insert(users["arjun"], main, NOTICE_30)
    item = one(users["maya"], main, cid)
    assert (item["status"], item["asked"]) == ("differs", "not agreed")
    assert item["found"] == [{"value": "30 days", "block_id": para}]


# ---------------------------------------------------------------------------------------------- which draft, which text
def test_each_copy_is_checked_on_its_own_words(env, users):
    cid = add(users, "The liability cap must be INR 3,000,000.")
    side = mkbranch(users["arjun"], env, "side")
    change(users["arjun"], side, SELLER, "3,000,000", "4,000,000")
    assert one(users["maya"], side, cid)["status"] == "differs"
    assert one(users["maya"], main_branch(env), cid)["status"] == "matches"


def test_updated_and_deleted_instructions(env, users):
    main = main_branch(env)
    cid = add(users, "The liability cap must be INR 4,000,000.")
    assert one(users["maya"], main, cid)["status"] == "differs"

    assert users["arjun"].put(f"/api/context/{cid}", {"text": "The liability cap must be INR 3,000,000.", "source": "call"}).status_code == 200
    item = one(users["maya"], main, cid)
    assert (item["instruction"], item["source"], item["asked"], item["status"]) == (
        "The liability cap must be INR 3,000,000.", "call", "INR 3,000,000", "matches")

    assert users["arjun"].delete(f"/api/context/{cid}").status_code == 200
    assert of(items(users["maya"], main), cid) == []


def test_only_this_cases_instructions_are_checked(env, users):
    here = add(users, "The liability cap must be INR 3,000,000.")
    there = add(users, "RESTRICTED: the liability cap must be INR 9,000,000.", case=R_)
    r = users["arjun"].get(url(main_branch(env)))
    assert r.status_code == 200, r.text
    assert of(r.json()["items"], here)
    assert there not in r.text and "RESTRICTED" not in r.text


# ---------------------------------------------------------------------------------------------- access
def test_only_firm_members_get_items(env, users):
    main = main_branch(env)
    cid = add(users, "ZEBRA: the liability cap must be INR 4,000,000.", "ZEBRA-SOURCE")
    for who in ("maya", "arjun", "nisha"):
        assert of(items(users[who], main), cid), who
    r = users["kabir"].get(url(main))
    assert r.status_code == 200, r.text
    assert r.json() == {"items": []}


def test_other_firm_and_removed_member_get_nothing(env, users):
    main = main_branch(env)
    add(users, "ZEBRA: the liability cap must be INR 4,000,000.")
    assert items(users["nisha"], main)

    r = users["leena"].get(url(main))
    assert r.status_code == 404 and "ZEBRA" not in r.text, r.text

    assert users["maya"].delete(f"/api/cases/{A}/members/{users['nisha'].id}").status_code == 200
    r = users["nisha"].get(url(main))
    assert r.status_code == 403 and "ZEBRA" not in r.text, r.text


# ---------------------------------------------------------------------------------------------- in a review
def test_review_checks_the_combined_text_not_one_copy(env, users):
    main = main_branch(env)
    cap_ask = add(users, "The liability cap must be INR 4,000,000.")
    date_ask = add(users, "The agreement takes effect on 1 July 2027.")
    notice_ask = add(users, "Use a notice period of 30 days.")
    side = mkbranch(users["arjun"], env, "side")
    change(users["arjun"], side, DATE, "15 June", "1 July")          # only the draft under review has the new date
    insert(users["arjun"], side, NOTICE_30)
    change(users["nisha"], main, SELLER, "3,000,000", "4,000,000")   # only the official copy has the new cap
    rid = open_review(env, users, side)
    assert make_preview(users, rid)["conflicts"] == []

    pv = preview_of(users["maya"], rid)
    combined = pv["instruction_check"]
    for cid in (cap_ask, date_ask, notice_ask):
        [item] = of(combined, cid)
        assert item["status"] == "matches", item
    assert one(users["maya"], side, cap_ask)["status"] == "differs"
    assert one(users["maya"], main, date_ask)["status"] == "differs"
    assert one(users["maya"], main, notice_ask)["status"] == "not_found"


def test_review_checks_the_wording_chosen_for_a_conflict(env, users):
    main = main_branch(env)
    cid = add(users, "The liability cap must be INR 4,000,000.")
    side = mkbranch(users["arjun"], env, "side")
    change(users["arjun"], side, SELLER, "3,000,000", "4,000,000")
    cap = change(users["nisha"], main, SELLER, "3,000,000", "5,000,000")
    rid = open_review(env, users, side)
    assert [c["block_id"] for c in make_preview(users, rid)["conflicts"]] == [cap]
    make_preview(users, rid, {cap: {"choice": "custom", "text": "The Seller’s liability is INR 4,800,000.", "reason": "Compromise"}})

    [item] = of(preview_of(users["maya"], rid)["instruction_check"], cid)
    assert item["status"] == "differs"
    assert item["found"] == [{"value": "INR 4,800,000", "block_id": cap}]


def test_a_difference_neither_changes_the_preview_nor_blocks_approval(env, users):
    side = mkbranch(users["arjun"], env, "side")
    change(users["arjun"], side, SELLER, "3,000,000", "4,000,000")
    rid = open_review(env, users, side)
    made = make_preview(users, rid)
    cid = add(users, "The liability cap must be INR 3,000,000.")      # added after the preview was made

    pv = preview_of(users["maya"], rid)
    [item] = of(pv["instruction_check"], cid)
    assert item["status"] == "differs"
    assert (pv["id"], pv["merged_hash"]) == (made["id"], made["merged_hash"])
    assert pv["instruction_check"] == items(users["maya"], side), "same items, same shape, as for a draft with this text"

    r = users["maya"].post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]})
    assert r.status_code == 200, r.text
    r = users["arjun"].post(f"/api/reviews/{rid}/merge")
    assert r.status_code == 200, r.text


def test_the_invited_reviewer_sees_no_check_in_a_review(env, users):
    cid = add(users, "ZEBRA: the liability cap must be INR 3,000,000.", "ZEBRA-SOURCE")
    side = mkbranch(users["arjun"], env, "side")
    change(users["arjun"], side, SELLER, "3,000,000", "4,000,000")
    rid = open_review(env, users, side)
    make_preview(users, rid)
    assert of(preview_of(users["maya"], rid)["instruction_check"], cid)

    assert preview_of(users["kabir"], rid)["instruction_check"] == []
    text = users["kabir"].get(f"/api/reviews/{rid}").text
    assert "ZEBRA" not in text and cid not in text
