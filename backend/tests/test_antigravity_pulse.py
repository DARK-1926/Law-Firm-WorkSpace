"""Problems a second AI review (Antigravity) found in client questions and Matter Pulse. Seven of the eight failed without the fixes;
one guards behaviour that already worked ("shall not exceed" still counts as a yes to the figure)."""
import sqlite3

from app import clock
from conftest import A
from helpers import mkbranch
from test_matter_pulse import (CONF, SELLER, acts, add_instruction, answer, approve_clause, apply_review, ask, bid_of, change,
                               check_item, check_items, markup_of, ok, row, sign_in_priya)


def cap_clause(env, users, new_text=None):
    a, main = users["arjun"], env.ids["agreement_doc"][1]
    cap = bid_of(a, main, SELLER)
    if new_text:
        change(a, main, cap, markup_of(a, main, cap), new_text)
    return a, main, cap


def test_a_yes_to_wording_that_turns_a_figure_down_changes_no_instruction(env, users):
    a, main, cap = cap_clause(env, users, "A liability cap of INR 9,000,000 is unacceptable to the Seller.")
    ins = add_instruction(users, "The liability cap should be INR 4,000,000.")
    answer(sign_in_priya(env), ask(users, main, cap), "yes")
    assert not any(i.get("updated_by_client") for i in check_items(users["maya"], main, ins))


def test_a_limit_worded_with_not_still_updates(env, users):
    a, main, cap = cap_clause(env, users)                                 # "shall not exceed INR 3,000,000"
    ins = add_instruction(users, "The liability cap should be INR 4,000,000.")
    answer(sign_in_priya(env), ask(users, main, cap), "yes")
    assert check_item(users["maya"], main, ins, "liability_cap")["updated_by_client"]


def test_an_instruction_with_two_figures_of_one_kind_is_left_alone(env, users):
    a, main, cap = cap_clause(env, users)
    ins = add_instruction(users, "The liability cap for India is INR 5,000,000. The liability cap for Europe is INR 20,000,000.")
    before = [i["asked"] for i in check_items(users["maya"], main, ins)]
    assert len(before) == 2
    answer(sign_in_priya(env), ask(users, main, cap), "yes")
    after = check_items(users["maya"], main, ins)
    assert [i["asked"] for i in after] == before and not any(i.get("updated_by_client") for i in after)


def test_a_confirmed_and_approved_clause_against_a_newer_instruction_is_not_settled(env, users):
    a, main, cap = cap_clause(env, users)
    answer(sign_in_priya(env), ask(users, main, cap), "yes")
    approve_clause(users, main, cap)
    assert row(users, cap)["next"] == []
    add_instruction(users, "The liability cap should be INR 4,000,000.")
    r = row(users, cap)
    assert r["differs"] and acts(r) == [("Legal team", "fix_or_ask")]


def test_a_step_of_someone_who_left_the_firm_side_goes_to_the_partners(env, users):
    a, main, cap = cap_clause(env, users)
    n, m = users["nisha"], users["maya"]
    answer(sign_in_priya(env), ask(users, main, cap, who="nisha"), "no")
    assert acts(row(users, cap)) == [("Nisha Verma", "reply")]
    ok(m.patch(f"/api/cases/{A}/members/{n.id}", {"role": "invited_reviewer"}))
    assert acts(row(users, cap)) == [("Maya Sen", "reply")]
    ok(m.delete(f"/api/cases/{A}/members/{n.id}"))
    assert acts(row(users, cap)) == [("Maya Sen", "reply")]


def test_the_confirmed_figure_is_not_readable_in_the_database_file(env, users):
    a, main, cap = cap_clause(env, users, "The liability cap is INR 7,777,321.")
    add_instruction(users, "The liability cap should be INR 4,000,000.")
    answer(sign_in_priya(env), ask(users, main, cap), "yes")
    conn = sqlite3.connect(str(env.tmp / "workspace.db"))
    stored = [str(v) for r in conn.execute("SELECT * FROM client_updates") for v in r]
    conn.close()
    assert stored and not any("7777321" in v or "7,777,321" in v for v in stored)


def test_a_newer_approval_wins_even_when_the_clock_has_not_moved(env, users, monkeypatch):
    a, main = users["arjun"], env.ids["agreement_doc"][1]
    conf = bid_of(a, main, CONF)
    side = mkbranch(a, env, "side")
    change(a, side, conf, "three years", "four years")
    stopped = clock.now() + 1000
    monkeypatch.setattr(clock, "now", lambda: stopped)
    apply_review(env, users, side)
    change(a, main, conf, "four years", "five years")
    approve_clause(users, main, conf)
    r = row(users, conf)
    assert r["partner"]["state"] == "approved" and "five years" in r["partner"]["approved_wording"], r


def test_a_yes_about_one_document_says_nothing_about_another(env, users):
    a, m = users["arjun"], users["maya"]
    main = env.ids["agreement_doc"][1]
    other = env.ids["note_doc"][1]
    other_blk = ok(a.get(f"/api/branches/{other}"))["blocks"][-1]
    change(a, other, other_blk["id"], other_blk["markup"], "The liability cap is INR 9,000,000.")
    ins = add_instruction(users, "The liability cap should be INR 3,000,000.")
    answer(sign_in_priya(env), ask(users, other, other_blk["id"]), "yes")
    here = check_item(m, main, ins, "liability_cap")
    assert "3,000,000" in here["asked"] and not here.get("updated_by_client"), here
    there = check_item(m, other, ins, "liability_cap")
    assert "9,000,000" in there["asked"] and there["updated_by_client"], there
