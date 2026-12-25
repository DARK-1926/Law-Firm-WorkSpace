"""What the approver sees, invitations, selected words, change notes, uploads and Word import."""
import io

import docx

from app import blocks as B, config, findings
from conftest import Who
from helpers import A

EMAIL = "nisha@mehtarao.example"


def doc_and_main(client):
    d = next(x for x in client.get(f"/api/cases/{A}").json()["documents"] if "agreement" in x["title"].lower())
    return d["id"], next(b["id"] for b in d["branches"] if b["name"] == "main")


def branch(client, name):
    did, main = doc_and_main(client)
    r = client.post(f"/api/documents/{did}/branches", {"name": name, "from_branch_id": main})
    assert r.status_code == 200, r.text
    return r.json()["id"], main


def blocks(client, bid):
    return client.get(f"/api/branches/{bid}").json()["blocks"]


def block_with(client, bid, words):
    return next(b for b in blocks(client, bid) if words in b["markup"])


def send(client, bid, op_id, **op):
    r = client.post(f"/api/branches/{bid}/ops", {"op": {"op_id": op_id, **op}})
    assert r.status_code == 200, r.text
    return r.json()


def edit(client, bid, words, old, new, op_id):
    b = block_with(client, bid, words)
    return send(client, bid, op_id, changes=[{"block_id": b["id"], "base": b["markup"], "new": b["markup"].replace(old, new)}])


def review(client, source, target):
    rid = client.post("/api/reviews", {"source_branch_id": source, "target_branch_id": target, "title": "t"}).json()["id"]
    client.post(f"/api/reviews/{rid}/submit")
    r = client.post(f"/api/reviews/{rid}/preview", {"resolutions": {}})
    assert r.status_code == 200, r.text
    return rid, client.get(f"/api/reviews/{rid}").json()["preview"]


def test_preview_lists_deleted_clause_and_its_open_comment(env, users):
    a = users["arjun"]
    source, main = branch(a, "cut")
    b = block_with(a, source, "3,000,000")
    a.post(f"/api/branches/{source}/comments", {"block_id": b["id"], "body": "keep this cap"})
    send(a, source, "op-delete-clause", deletes=[{"block_id": b["id"], "base": b["markup"]}])
    _, pv = review(a, source, main)
    first = pv["changes"][0]
    assert first["status"] == "removed" and "3,000,000" in first["before"]
    assert first["open_comments"][0]["body"] == "keep this cap"


def test_preview_flags_wording_combined_from_both_drafts(env, users):
    a = users["arjun"]
    source, main = branch(a, "amount")
    edit(a, source, "3,000,000", "3,000,000", "4,000,000", "op-source-amount")
    b = block_with(a, main, "3,000,000")
    send(a, main, "op-target-words", changes=[{"block_id": b["id"], "base": b["markup"], "new": "Note: " + b["markup"]}])
    _, pv = review(a, source, main)
    c = pv["combined"][0]
    assert "4,000,000" in c["result"] and c["result"].startswith("Note: ") and "3,000,000" in c["base"]


def test_open_editing_conflict_blocks_approval(env, users):
    a, m = users["arjun"], users["maya"]
    source, main = branch(a, "conflicted")
    b = block_with(a, source, "3,000,000")
    send(a, source, "op-first-writer", changes=[{"block_id": b["id"], "base": b["markup"], "new": b["markup"].replace("3,000,000", "4,000,000")}])
    send(users["nisha"], source, "op-second-writer", changes=[{"block_id": b["id"], "base": b["markup"], "new": b["markup"].replace("3,000,000", "5,000,000")}])
    rid, pv = review(a, source, main)
    assert pv["open_conflicts"]
    r = m.post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]})
    assert r.status_code == 409 and "unresolved editing conflict" in r.json()["detail"]


def test_old_invite_cannot_restore_removed_member(env, users):
    m, n = users["maya"], users["nisha"]
    # an invitation left unused while the person is (or becomes) a member
    token = m.post(f"/api/cases/{A}/invitations", {"email": EMAIL, "role": "editor"}).json()["token"]
    assert n.post("/api/invitations/accept", {"token": token}).status_code == 400      # already a member
    assert m.delete(f"/api/cases/{A}/members/{n.id}").status_code == 200
    assert n.post("/api/invitations/accept", {"token": token}).status_code == 400
    assert n.get(f"/api/cases/{A}").status_code == 403
    fresh = m.post(f"/api/cases/{A}/invitations", {"email": EMAIL, "role": "editor"}).json()      # a NEW invite still works
    assert [i["id"] for i in m.get(f"/api/cases/{A}/invitations").json()] == [fresh["id"]]
    assert n.post("/api/invitations/accept", {"token": fresh["token"]}).status_code == 200


def test_cancelled_invite_cannot_be_used(env, users):
    m = users["maya"]
    inv = m.post(f"/api/cases/{A}/invitations", {"email": "leena@iyermenon.example", "role": "invited_reviewer"}).json()
    assert users["arjun"].delete(f"/api/invitations/{inv['id']}").status_code == 403
    assert m.delete(f"/api/invitations/{inv['id']}").status_code == 200
    assert users["leena"].post("/api/invitations/accept", {"token": inv["token"]}).status_code == 400


def test_comment_and_ai_follow_the_selected_words_after_text_moves(env, users):
    a = users["arjun"]
    source, _ = branch(a, "drift")
    b = block_with(a, source, "3,000,000")
    start = B.plain(b["markup"]).index("INR 3,000,000")
    end = start + len("INR 3,000,000")
    send(users["nisha"], source, "op-insert-before", changes=[{"block_id": b["id"], "base": b["markup"], "new": "For clarity, " + b["markup"]}])
    r = a.post(f"/api/branches/{source}/comments", {"block_id": b["id"], "body": "check", "start": start, "end": end, "quote": "INR 3,000,000"})
    assert r.status_code == 200
    assert a.get(f"/api/branches/{source}").json()["comments"][-1]["quote"] == "INR 3,000,000"
    ai = a.post(f"/api/branches/{source}/ai", {"block_id": b["id"], "start": start, "end": end, "quote": "INR 3,000,000", "instruction": "x"})
    assert ai.status_code == 200, ai.text
    assert a.get(f"/api/ai/{ai.json()['id']}").json()["selection"] == "INR 3,000,000"
    assert a.get(f"/api/branches/{source}/ai").json()[0]["id"] == ai.json()["id"]
    gone = a.post(f"/api/branches/{source}/comments", {"block_id": b["id"], "body": "x", "start": 0, "end": 4, "quote": "words that are not there"})
    assert gone.status_code == 400


def test_saved_versions_have_change_notes(env, users):
    a = users["arjun"]
    source, _ = branch(a, "notes")
    edit(a, source, "3,000,000", "3,000,000", "4,000,000", "op-note-check")
    assert a.get(f"/api/branches/{source}/history").json()[0]["note"] == "Edited 1 paragraph(s)"
    assert a.post(f"/api/branches/{source}/versions", {"note": "Raised the cap for the client"}).status_code == 200
    top = a.get(f"/api/branches/{source}/history").json()[0]
    assert (top["kind"], top["note"]) == ("version", "Raised the cap for the client")
    assert a.post(f"/api/branches/{source}/versions", {"note": "  "}).status_code == 400


def test_upload_can_join_the_review_table_and_bad_input_is_refused(env, users):
    a = users["arjun"]
    d = docx.Document()
    d.add_paragraph("The liability cap is Rs. 50 lakh.")
    d.add_paragraph("This agreement takes effect on June 15, 2027.")
    d.add_paragraph("Either party may terminate with thirty (30) days' prior written notice.")
    d.add_paragraph("Payment is due within 45 days of the invoice notice.")
    buf = io.BytesIO(); d.save(buf)
    r = a.c.post(f"/api/cases/{A}/files", headers=a.h, files={"file": ("new terms.docx", buf.getvalue())})
    assert r.status_code == 200, r.text
    fid = r.json()["file_id"]
    assert a.post(f"/api/files/{fid}/review-source", {"on": True}).status_code == 200
    values = {(row["kind"], e["value"]) for row in a.get(f"/api/cases/{A}/review-table").json() for e in row["entries"] if e.get("file_id") == fid}
    assert values == {("liability_cap", "Rs. 50 lakh"), ("effective_date", "June 15, 2027"), ("notice_period", "30 days")}
    assert a.c.post(f"/api/files/{fid}/versions", headers=a.h, files={"file": ("x.pdf", b"%PDF-1.4 nothing")}).status_code == 400
    assert a.post(f"/api/cases/{A}/corrections", {"kind": "liability_cap", "value": "banana"}).status_code == 400


def test_extraction_formats():
    assert sorted(x[1] for x in findings.find_dates("15/06/2027, June 16, 2027, 2027-07-01 and 1st August 2027")) == ["2027-06-15", "2027-06-16", "2027-07-01", "2027-08-01"]
    assert [findings.amount_of(m) for m in findings.AMT_RE.finditer("INR 5 million, Rs. 2 crore, ₹3,000,000")] == ["5000000", "20000000", "3000000"]


def test_word_toolbar_lists_and_hyperlink_text_survive_import():
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    d = docx.Document()
    p = d.add_paragraph("first item", style="List Paragraph")
    num = d.styles["List Bullet"].element.pPr.numPr
    p._p.get_or_add_pPr().append(__import__("copy").deepcopy(num))
    q = d.add_paragraph("See ")
    link, run, text = OxmlElement("w:hyperlink"), OxmlElement("w:r"), OxmlElement("w:t")
    link.set(qn("w:anchor"), "x"); text.text = "the schedule"; run.append(text); link.append(run); q._p.append(link)
    buf = io.BytesIO(); d.save(buf)
    got, warnings = B.import_docx(buf.getvalue())
    assert [(b["type"], B.plain(b["markup"])) for b in got] == [("bullet", "first item"), ("paragraph", "See the schedule")]
    assert warnings == []


def test_second_conflict_on_a_deleted_paragraph_cannot_overwrite_the_first(env, users):
    a, n = users["arjun"], users["nisha"]
    source, _ = branch(a, "restore")
    before = blocks(a, source)
    b = block_with(a, source, "3,000,000")
    send(a, source, "op-delete-first", deletes=[{"block_id": b["id"], "base": b["markup"]}])
    send(a, source, "op-late-edit-one", changes=[{"block_id": b["id"], "base": b["markup"], "new": b["markup"].replace("3,000,000", "4,000,000")}])
    send(n, source, "op-late-edit-two", changes=[{"block_id": b["id"], "base": b["markup"], "new": b["markup"].replace("3,000,000", "5,000,000")}])
    first, second = a.get(f"/api/branches/{source}").json()["conflicts"]
    assert {first["by"], second["by"]} == {"Arjun Rao", "Nisha Verma"}
    assert a.post(f"/api/conflicts/{first['id']}/resolve", {"choice": "incoming"}).status_code == 200
    r = a.post(f"/api/conflicts/{second['id']}/resolve", {"choice": "incoming"})
    assert r.status_code == 409
    after = blocks(a, source)
    assert [x["id"] for x in after] == [x["id"] for x in before]                 # back in its old place
    assert [x["type"] for x in after] == [x["type"] for x in before]


def test_choice_is_not_reused_when_the_wording_changes_and_reasons_stay_readable(env, users):
    a, m = users["arjun"], users["maya"]
    source, main = branch(a, "six")
    edit(a, source, "3,000,000", "3,000,000", "6,000,000", "op-six-source")
    edit(a, main, "3,000,000", "3,000,000", "4,000,000", "op-four-target")
    rid, pv = review(a, source, main)
    cid = pv["conflicts"][0]["block_id"]
    choice = {cid: {"choice": "theirs", "reason": "client confirmed six"}}
    assert a.post(f"/api/reviews/{rid}/preview", {"resolutions": choice}).status_code == 200
    edit(a, main, "4,000,000", "4,000,000", "9,000,000", "op-nine-target")
    assert a.get(f"/api/reviews/{rid}").json()["preview_withdrawn"] is True
    a.post(f"/api/reviews/{rid}/preview", {"resolutions": choice})
    pv = a.get(f"/api/reviews/{rid}").json()["preview"]
    assert pv["unresolved"] == [cid] and pv["warnings"]
    a.post(f"/api/reviews/{rid}/preview", {"resolutions": choice})              # chosen again, with the new wording on screen
    pv = a.get(f"/api/reviews/{rid}").json()["preview"]
    assert pv["unresolved"] == []
    assert m.post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 200
    assert a.post(f"/api/reviews/{rid}/merge").status_code == 200
    d = a.get(f"/api/reviews/{rid}").json()
    assert d["decisions"][0]["reason"] == "client confirmed six" and d["merge"]["base_label"].startswith("version #")


def test_move_survives_an_addition_beside_it():
    from app import merge3
    block = lambda i: {"id": i, "type": "paragraph", "level": 0, "markup": i}
    base = [block(i) for i in "abcdef"]
    ours = [block(i) for i in "abcndef"]                       # target adds n after c
    theirs = [block(i) for i in "abdefc"]                      # source moves c to the end
    out = merge3.merge_documents(base, ours, theirs)
    assert "".join(x["id"] for x in out["blocks"]) == "abndefc" and out["warnings"] == []
    both = merge3.merge_documents(base, [block(i) for i in "abcxdef"], [block(i) for i in "abcydef"])
    assert "".join(x["id"] for x in both["blocks"]) == "abcxydef" and "same place" in both["warnings"][0]


def test_word_numbering_restarts_and_page_margin_text_is_not_part_of_the_document():
    bl = [B.new_block(t, w, 1 if t == "heading" else 0) for t, w in (("heading", "A"), ("number", "one"), ("number", "two"), ("heading", "B"), ("number", "again"))]
    d = docx.Document(io.BytesIO(B.export_docx(bl)))
    ids = [p._p.pPr.numPr.numId.val for p in d.paragraphs if p.style.name == "List Number"]
    assert ids[0] == ids[1] != ids[2]
    pdf = (config.BASE_DIR.parent / "sample_data" / "sources" / "02_commercial_terms.pdf").read_bytes()
    text = " ".join(B.plain(b["markup"]) for b in B.extract_pdf(pdf)[0])
    assert "1 July 2027" in text and "Assignment document" not in text and "WORKSPACE" not in text


def test_archive_search_and_outside_role(env, users):
    a, m = users["arjun"], users["maya"]
    source, _ = branch(a, "searchable")
    edit(a, source, "3,000,000", "3,000,000", "7,654,321", "op-search-me")
    hits = a.get(f"/api/search?q=7,654,321&case_id={A}").json()
    assert [h["branch_id"] for h in hits] == [source]
    fid = next(f["id"] for f in a.get(f"/api/cases/{A}").json()["tree"]["files"] if f["name"].startswith("02_"))
    assert a.post(f"/api/files/{fid}/archive", {"on": True}).status_code == 200
    table = a.get(f"/api/cases/{A}/review-table").json()
    assert {e["badge"] for row in table for e in row["entries"] if e.get("file_id") == fid} == {"Older version"}
    inv = m.post(f"/api/cases/{A}/invitations", {"email": "leena@iyermenon.example", "role": "invited_reviewer"}).json()
    assert users["leena"].post("/api/invitations/accept", {"token": inv["token"]}).status_code == 200
    assert m.patch(f"/api/cases/{A}/members/{users['leena'].id}", {"role": "editor"}).status_code == 400
    assert users["leena"].get(f"/api/cases/{A}").status_code == 200              # not locked out by the refused change


def test_moved_on_one_side_and_deleted_on_the_other_is_a_conflict():
    from app import merge3
    block = lambda i: {"id": i, "type": "paragraph", "level": 0, "markup": i}
    base = [block(i) for i in "abcdef"]
    deleted, moved = [block(i) for i in "abdef"], [block(i) for i in "abdefc"]
    for ours, theirs in ((deleted, moved), (moved, deleted)):
        out = merge3.merge_documents(base, ours, theirs)
        assert [c["kind"] for c in out["conflicts"]] == ["move_vs_delete"]


def test_bad_or_blank_merge_choices_are_refused(env, users):
    a = users["arjun"]
    source, main = branch(a, "bad-input")
    edit(a, source, "3,000,000", "3,000,000", "6,000,000", "op-bad-source")
    edit(a, main, "3,000,000", "3,000,000", "4,000,000", "op-bad-target")
    rid, pv = review(a, source, main)
    cid = pv["conflicts"][0]["block_id"]
    for bad in ("theirs", {"choice": "theirs", "reason": 5}):
        assert a.post(f"/api/reviews/{rid}/preview", {"resolutions": {cid: bad}}).status_code == 400
    for blank in ("", "  ", "<b></b>"):
        a.post(f"/api/reviews/{rid}/preview", {"resolutions": {cid: {"choice": "custom", "text": blank, "reason": "r"}}})
        assert a.get(f"/api/reviews/{rid}").json()["preview"]["unresolved"] == [cid]


def test_two_changes_inside_one_date_or_amount_are_a_conflict_not_a_blend():
    from app import merge3
    base = "Signing is on 15 June 2027 and the cap is INR 3,000,000."
    day, year = base.replace("15 June", "20 June"), base.replace("2027", "2028")
    assert merge3.merge_text(base, day, year)[1] is True
    elsewhere = base.replace("Signing", "Completion")
    merged, conflict = merge3.merge_text(base, day, elsewhere)
    assert not conflict and "20 June 2027" in merged and "Completion" in merged
    assert merge3.merge_text(base, day, day.replace("Signing", "Completion"))[1] is False   # same new date from both


def test_approval_is_void_when_the_partner_stops_being_one(env, users, conn):
    a, m = users["arjun"], users["maya"]
    source, main = branch(a, "demote")
    edit(a, source, "3,000,000", "3,000,000", "4,000,000", "op-demote-src")
    rid, pv = review(a, source, main)
    assert m.post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 200
    assert m.patch(f"/api/cases/{A}/members/{users['arjun'].id}", {"role": "partner"}).status_code == 200
    assert a.patch(f"/api/cases/{A}/members/{users['maya'].id}", {"role": "editor"}).status_code == 200
    assert a.get(f"/api/reviews/{rid}").json()["state"] == "In Review"
    assert a.post(f"/api/reviews/{rid}/merge").status_code == 409
    assert a.post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 200


def test_table_shows_unclear_sentences_instead_of_skipping_them():
    bl = [B.new_block("paragraph", "The effective date is 5 April 2030, or 9 May 2030 if delayed."),
          B.new_block("paragraph", "The liability cap is INR 100 for goods and INR 200 for services."),
          B.new_block("paragraph", "The agreement takes effect on 29 February 2027.")]
    got = findings.extract_from_blocks(bl)
    assert [f["label"] for f in got] == ["unclear", "unclear", "unclear"]
    assert "Not a real date" in got[2]["raw"]


def test_refused_merge_is_recorded(env, users, conn):
    a, m = users["arjun"], users["maya"]
    source, main = branch(a, "refused")
    edit(a, source, "3,000,000", "3,000,000", "4,000,000", "op-ref-src")
    rid, pv = review(a, source, main)
    assert m.post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 200
    edit(a, source, "4,000,000", "4,000,000", "4,500,000", "op-ref-src2")
    assert a.post(f"/api/reviews/{rid}/merge").status_code == 409
    assert conn.execute("SELECT COUNT(*) c FROM audit_log WHERE action='review.merge_refused' AND target_id=?", (rid,)).fetchone()["c"] == 1


def test_partner_can_approve_the_same_preview_again_after_demotion_and_restore(env, users, conn):
    a, m = users["arjun"], users["maya"]
    source, main = branch(a, "again")
    edit(a, source, "3,000,000", "3,000,000", "4,000,000", "op-again-src")
    rid, pv = review(a, source, main)
    assert m.post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 200
    assert m.patch(f"/api/cases/{A}/members/{users['arjun'].id}", {"role": "partner"}).status_code == 200
    assert a.patch(f"/api/cases/{A}/members/{users['maya'].id}", {"role": "editor"}).status_code == 200
    assert a.patch(f"/api/cases/{A}/members/{users['maya'].id}", {"role": "partner"}).status_code == 200
    assert m.post(f"/api/reviews/{rid}/approve", {"preview_id": pv["id"]}).status_code == 200
    d = a.get(f"/api/reviews/{rid}").json()
    assert sorted(x["status"] for x in d["approvals"]) == ["superseded", "valid"]
    assert d["preview"]["target_changes"] == []


def test_written_and_hindi_dates_are_one_value():
    from app import merge3
    for base, x, y in (("Due on 15th of June 2027.", "Due on 1st of June 2027.", "Due on 15th of June 2028."),
                       ("तारीख 15 जून 2027 है।", "तारीख 20 जून 2027 है।", "तारीख 15 जून 2028 है।")):
        assert merge3.merge_text(base, x, y)[1] is True


def test_notice_of_an_invoice_and_insurance_premium_are_not_values():
    bl = [B.new_block("paragraph", "Payment is due within 45 days of notice of an invoice."),
          B.new_block("paragraph", "The liability insurance premium is INR 9,000 a year.")]
    assert findings.extract_from_blocks(bl) == []
    keep = [B.new_block("paragraph", "Either party may terminate on 30 days' notice of any such breach."),
            B.new_block("paragraph", "Total liability shall not exceed INR 5,000,000, excluding insurance proceeds.")]
    assert [f["kind"] for f in findings.extract_from_blocks(keep)] == ["notice_period", "liability_cap"]


def test_invitation_needs_a_real_email_and_ai_needs_an_instruction(env, users):
    assert users["maya"].post(f"/api/cases/{A}/invitations", {"email": "  ", "role": "editor"}).status_code == 400
    did, bid, _ = env.ids["agreement_doc"]
    cap = block_with(users["arjun"], bid, "3,000,000")
    r = users["arjun"].post(f"/api/branches/{bid}/ai", {"block_id": cap["id"], "start": 0, "end": 10, "instruction": "  "})
    assert r.status_code == 400
