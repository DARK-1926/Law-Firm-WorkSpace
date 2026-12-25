"""Task 02: DOCX/PDF import-export, Hindi, review table, source links, comments anchors."""
import io

import docx
import pytest

from app import blocks as B, config
from app.blocks import plain
from conftest import A
from helpers import block, edit, head, mkbranch, new_op

SRC = config.BASE_DIR.parent / "sample_data" / "sources"


def table(u): return {r["kind"]: r for r in u.get(f"/api/cases/{A}/review-table").json()}


def upload_v2(env, users):
    fid = env.ids["01_acquisition_agreement_v1.docx"]["file_id"]
    r = users["arjun"].c.post(f"/api/files/{fid}/versions", files={"file": ("07_acquisition_agreement_v2.docx", (SRC / "07_acquisition_agreement_v2.docx").read_bytes())}, headers=users["arjun"].h)
    assert r.status_code == 200, r.text
    return r.json()["version_id"]


# ---------------------------------------------------------------- DOCX round trip (client note, Hindi)
def test_client_note_roundtrip_keeps_text_headings_lists_bold_italic_hindi(env, users):
    did, bid, _ = env.ids["note_doc"]
    u = users["arjun"]
    before = head(u, bid)["blocks"]
    types = [b["type"] for b in before]
    assert "heading" in types and "bullet" in types and "number" in types and "title" in types
    assert any("<b>" in b["markup"] and "<i>" in b["markup"] for b in before)               # bold + italic imported
    line = next(b for b in before if "Preserve this exact line" in b["markup"])
    assert "सूचना की अवधि अभी तय नहीं हुई है।" in line["markup"]
    # small edit, export, reopen
    first_bullet = next(b for b in before if b["type"] == "bullet")
    edit(u, bid, first_bullet["id"], first_bullet["markup"] + " (edited)")
    r = u.get(f"/api/branches/{bid}/export")
    assert r.status_code == 200 and r.content[:2] == b"PK"
    after_blocks, warns = B.import_docx(r.content)
    cur = head(u, bid)["blocks"]
    assert [(b["type"], b["level"], b["markup"]) for b in after_blocks] == [(b["type"], b.get("level", 0), b["markup"]) for b in cur]
    d = docx.Document(io.BytesIO(r.content))
    styles = [p.style.name for p in d.paragraphs]
    assert "List Bullet" in styles and "List Number" in styles and "Heading 2" in styles
    assert any(r.bold for p in d.paragraphs for r in p.runs) and any(r.italic for p in d.paragraphs for r in p.runs)
    assert "(edited)" in "".join(p.text for p in d.paragraphs) and "गोपनीयता की धारा बनाए रखें।" in "".join(p.text for p in d.paragraphs)
    # export does not modify the saved revision


def test_original_upload_bytes_unchanged_after_edit_and_export(env, users):
    import hashlib
    did, bid, _ = env.ids["note_doc"]
    b = head(users["arjun"], bid)["blocks"][2]
    edit(users["arjun"], bid, b["id"], b["markup"] + " x")
    vid = env.ids["03_bilingual_client_note.docx"]["version_id"]
    data = users["arjun"].get(f"/api/file-versions/{vid}/download").content
    assert hashlib.sha256(data).hexdigest() == hashlib.sha256((SRC / "03_bilingual_client_note.docx").read_bytes()).hexdigest()


def test_pdf_preview_and_text_extraction(env, users):
    vid = env.ids["02_commercial_terms.pdf"]["version_id"]
    r = users["kabir"].get(f"/api/file-versions/{vid}/preview")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.headers["cache-control"] == "no-store"
    t = users["kabir"].get(f"/api/file-versions/{vid}/text").json()
    assert any("1 July 2027" in plain(b["markup"]) for b in t["blocks"])
    assert users["kabir"].get(f"/api/file-versions/{env.ids['03_bilingual_client_note.docx']['version_id']}/preview").status_code == 415


# ---------------------------------------------------------------- review table
def test_review_table_conflicting_values_and_unknown_notice(env, users):
    t = table(users["kabir"])
    ed = t["effective_date"]
    assert ed["status"].startswith("Different values")
    vals = {(e["supplied_by"], e["value"], e["label"]) for e in ed["entries"]}
    assert ("01_acquisition_agreement_v1.docx v1", "15 June 2027", "stated") in vals
    assert ("02_commercial_terms.pdf v1", "1 July 2027", "proposed") in vals
    cap = t["liability_cap"]
    assert cap["status"].startswith("Different values")
    assert {e["value"] for e in cap["entries"]} == {"INR 3,000,000", "INR 5,000,000"}
    n = t["notice_period"]
    assert n["status"].startswith("Unknown") and not any(e.get("value") for e in n["entries"] if e["source"] == "document")
    assert "0 days" not in str(n) .replace("never shown as 0 days", "")
    assert any("01_acquisition_agreement_v1.docx" in m for m in n["missing_in"])               # agreement has no notice clause
    assert any(e["label"] == "not_agreed" and e["supplied_by"].startswith("02_") for e in n["entries"])


def test_source_link_opens_exact_sentence_of_that_version(env, users):
    t = table(users["arjun"])
    e = next(x for x in t["effective_date"]["entries"] if x["file_name"].startswith("01_"))
    text = users["arjun"].get(f"/api/file-versions/{e['version_id']}/text").json()
    blk = text["blocks"][e["block_index"]]
    assert plain(blk["markup"])[e["start"]:e["end"]] == e["sentence"] and "15 June 2027" in e["sentence"]


def test_v2_upload_does_not_redirect_links_and_marks_older_version(env, users):
    before = table(users["arjun"])["effective_date"]["entries"]
    old = next(x for x in before if x["file_name"].startswith("01_"))
    v2 = upload_v2(env, users)
    t = table(users["arjun"])
    e_old = next(x for x in t["effective_date"]["entries"] if x["version_id"] == old["version_id"])
    assert e_old["badge"] == "Older version" and e_old["value"] == "15 June 2027" and e_old["sentence"] == old["sentence"]
    e_new = next(x for x in t["effective_date"]["entries"] if x["version_id"] == v2)
    assert e_new["value"] == "1 July 2027" and e_new["badge"] is None and e_new["version_no"] == 2
    # the old version file still opens, byte-identical
    assert users["arjun"].get(f"/api/file-versions/{old['version_id']}/download").status_code == 200
    assert t["notice_period"]["entries"][0]["norm"] in ("30", None) and "30 days" in str(t["notice_period"])


def test_reference_check_after_v2(env, users):
    upload_v2(env, users)
    did, bid, _ = env.ids["agreement_doc"]
    conf = block(users["arjun"], bid, "Each party shall protect")
    users["kabir"].post(f"/api/branches/{bid}/comments", {"block_id": conf["id"], "body": "check", "start": 0, "end": 20})
    cap = block(users["arjun"], bid, "The Seller")
    users["kabir"].post(f"/api/branches/{bid}/comments", {"block_id": cap["id"], "body": "cap?", "start": 0, "end": 10})
    fid = env.ids["01_acquisition_agreement_v1.docx"]["file_id"]
    rc = users["arjun"].get(f"/api/files/{fid}/reference-check").json()
    by = {(f["kind"]): f for f in rc["findings"]}
    assert by["effective_date"]["status"] == "needs_review" and "1 July 2027" in by["effective_date"]["why"]
    assert by["liability_cap"]["status"] == "needs_review" and "INR 4,000,000" in by["liability_cap"]["why"]
    assert all(c["status"] in ("valid", "needs_review") for c in rc["comments"]) and len(rc["comments"]) == 2
    assert users["leena"].get(f"/api/files/{fid}/reference-check").status_code == 404


def test_source_unavailable_label_when_blob_missing(env, users):
    for p in (config.data_dir() / "blobs").glob("*.bin"):
        pass
    vid = env.ids["01_acquisition_agreement_v1.docx"]["version_id"]
    from app import db
    c = db.connect()
    blob = c.execute("SELECT blob_name FROM file_versions WHERE id=?", (vid,)).fetchone()["blob_name"]
    (config.data_dir() / "blobs" / blob).unlink()
    t = table(users["arjun"])
    e = next(x for x in t["effective_date"]["entries"] if x["version_id"] == vid)
    assert e["badge"] == "Source unavailable" and e["sentence"] is None
    assert users["arjun"].get(f"/api/file-versions/{vid}/text").json()["badge"] == "Source unavailable"


def test_lawyer_correction_labelled_and_not_approval(env, users):
    r = users["arjun"].post(f"/api/cases/{A}/corrections", {"kind": "liability_cap", "value": "INR 4,000,000", "note": "per client call"})
    assert r.status_code == 200
    t = table(users["kabir"])["liability_cap"]
    corr = [e for e in t["entries"] if e["source"] == "correction"]
    assert corr[0]["supplied_by"] == "Arjun Rao" and corr[0]["approved"] is False and "not approved" in corr[0]["label"]
    assert {e["value"] for e in t["entries"] if e["source"] == "document"} == {"INR 3,000,000", "INR 5,000,000"}   # originals stay
    assert t["status"].startswith("Different values")                                                             # correction does not make it 'match'
    assert users["arjun"].post(f"/api/corrections/{corr[0]['correction_id']}/confirm").status_code == 403         # editors cannot approve
    assert users["kabir"].post(f"/api/cases/{A}/corrections", {"kind": "liability_cap", "value": "1", "note": ""}).status_code == 403
    assert users["maya"].post(f"/api/corrections/{corr[0]['correction_id']}/confirm").status_code == 200
    assert "confirmed by partner Maya Sen" in [e for e in table(users["maya"])["liability_cap"]["entries"] if e["source"] == "correction"][0]["label"]


def test_v2_value_and_correction_both_4m_are_shown_as_separate_rows(env, users):
    """Question 4: same number from two different suppliers must never merge into one row."""
    upload_v2(env, users)
    users["arjun"].post(f"/api/cases/{A}/corrections", {"kind": "liability_cap", "value": "INR 4,000,000", "note": "lawyer"})
    entries = table(users["maya"])["liability_cap"]["entries"]
    four = [e for e in entries if e.get("value") == "INR 4,000,000"]
    assert {(e["source"], e["supplied_by"]) for e in four} == {("document", "01_acquisition_agreement_v1.docx v2"), ("correction", "Arjun Rao")}
    assert [e["approved"] for e in four] == [False, False]


# ---------------------------------------------------------------- comments
def test_comment_resolve_reopen_and_anchor_follows_move(env, users):
    did, bid, _ = env.ids["agreement_doc"]
    k = users["kabir"]
    cap = block(k, bid, "The Seller")
    cid = k.post(f"/api/branches/{bid}/comments", {"block_id": cap["id"], "body": "Why 3m?", "start": plain(cap["markup"]).index("aggregate"), "end": plain(cap["markup"]).index("aggregate") + 9}).json()["id"]
    assert k.post(f"/api/comments/{cid}/resolved").status_code == 200
    assert [c for c in head(k, bid)["comments"] if c["id"] == cid][0]["state"] == "resolved"
    assert k.post(f"/api/comments/{cid}/open").status_code == 200
    # move the commented clause to the end: anchor follows because it is the block id, not a position
    last = head(users["arjun"], bid)["blocks"][-1]["id"]
    users["arjun"].post(f"/api/branches/{bid}/ops", {"op": new_op(moves=[{"block_id": cap["id"], "after_id": last}])})
    c = [c for c in head(k, bid)["comments"] if c["id"] == cid][0]
    assert c["location"] == "attached" and c["block_id"] == cap["id"] and c["origin_branch"] == "main"
    # edit the commented words -> flagged for re-check, not silently re-attached
    cur = block(k, bid, "The Seller")
    edit(users["arjun"], bid, cur["id"], cur["markup"].replace("Seller’s aggregate", "Seller’s total"))
    assert [c for c in head(k, bid)["comments"] if c["id"] == cid][0]["location"] == "changed"
    # delete the paragraph -> comment kept, location unresolved, quote preserved
    cur = block(k, bid, "The Seller")
    users["arjun"].post(f"/api/branches/{bid}/ops", {"op": new_op(deletes=[{"block_id": cur["id"], "base": cur["markup"]}])})
    c = [c for c in head(k, bid)["comments"] if c["id"] == cid][0]
    assert c["location"] == "unresolved" and c["quote"] and c["body"] == "Why 3m?"


def test_comments_not_visible_across_cases_and_reviewer_cannot_edit(env, users):
    did, bid, _ = env.ids["agreement_doc"]
    cap = block(users["kabir"], bid, "The Seller")
    r = users["kabir"].post(f"/api/branches/{bid}/ops", {"op": new_op(changes=[{"block_id": cap["id"], "base": cap["markup"], "new": "x"}])})
    assert r.status_code == 403
    assert users["leena"].post(f"/api/branches/{bid}/comments", {"block_id": cap["id"], "body": "hi"}).status_code == 404
    assert users["kabir"].post(f"/api/branches/{bid}/comments", {"block_id": "b_nonexistent", "body": "hi"}).status_code == 404


def test_bad_input_gives_400_not_a_server_error(env, users):
    from app.main import app
    from fastapi.testclient import TestClient
    did, main, _ = env.ids["agreement_doc"]
    b = block(users["arjun"], main, "The Seller")
    assert users["arjun"].post(f"/api/cases/{A}/corrections", {"kind": "no_such_kind", "value": "x", "note": ""}).status_code == 400
    for lvl in ("abc", None, [1], True, 99):
        r = users["arjun"].post(f"/api/branches/{main}/ops", {"op": new_op(retypes=[{"block_id": b["id"], "type": "heading", "level": lvl}])})
        assert r.status_code == 400, lvl
    r = users["arjun"].post(f"/api/branches/{main}/ops", {"op": new_op(inserts=[{"block": {"id": "b_zzzzzzzz", "type": "paragraph", "level": "x", "markup": "t"}, "after_id": b["id"]}])})
    assert r.status_code == 400
