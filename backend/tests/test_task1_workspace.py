"""Task 01: login, firms/cases, RBAC, encrypted files, upload validation, search, invitations, revocation."""
import io
import zipfile

import pytest

from app import authz, clock, config, db, files as F
from conftest import A, B_, R_, Who


def fv(env, name): return env.ids[name]["version_id"]
def ff(env, name): return env.ids[name]["file_id"]


def test_allowed_reads_maya_aravali_leena_malabar(env, users):
    r = users["maya"].get(f"/api/file-versions/{fv(env,'08_aravali_restricted_dispute.pdf')}/download")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    r = users["leena"].get(f"/api/file-versions/{fv(env,'09_malabar_supplier_agreement.docx')}/download")
    assert r.status_code == 200


@pytest.mark.parametrize("who,name", [("nisha", "08_aravali_restricted_dispute.pdf"), ("kabir", "08_aravali_restricted_dispute.pdf"),
                                      ("leena", "08_aravali_restricted_dispute.pdf"),
                                      ("maya", "09_malabar_supplier_agreement.docx"), ("arjun", "09_malabar_supplier_agreement.docx"),
                                      ("nisha", "09_malabar_supplier_agreement.docx"), ("kabir", "09_malabar_supplier_agreement.docx"),
                                      ("leena", "01_acquisition_agreement_v1.docx"), ("leena", "02_commercial_terms.pdf")])
def test_blocked_reads_by_id_preview_text_download_search(env, users, who, name):
    v = fv(env, name)
    for url in (f"/api/file-versions/{v}/download", f"/api/file-versions/{v}/preview", f"/api/file-versions/{v}/text"):
        r = users[who].get(url)
        assert r.status_code == 404, (url, r.status_code)
        assert "Aravali" not in r.text and "Malabar" not in r.text and name not in r.text   # no name leak in the error
    # same answer as a file id that does not exist at all
    assert users[who].get("/api/file-versions/fv_doesnotexist/download").json() == users[who].get(f"/api/file-versions/{v}/download").json()
    # search by a word that only exists in that file
    word = {"08": "ARAVALI-PRIVATE-7421", "09": "MALABAR-PRIVATE-3902"}.get(name[:2])
    if word:
        hits = users[who].get("/api/search", params={"q": word}).json()
        assert hits == []


def test_search_finds_only_permitted_cases(env, users):
    assert users["maya"].get("/api/search", params={"q": "ARAVALI-PRIVATE"}).json()[0]["name"].startswith("08_")
    assert users["leena"].get("/api/search", params={"q": "MALABAR-PRIVATE"}).json()[0]["name"].startswith("09_")
    assert users["nisha"].get("/api/search", params={"q": "ARAVALI-PRIVATE"}).json() == []
    assert users["leena"].get("/api/search", params={"q": "liability"}).json() == []
    # searching with a case id the user cannot read returns nothing (not an error that reveals the case)
    assert users["nisha"].get("/api/search", params={"q": "Aravali", "case_id": R_}).json() == []


def test_case_list_and_overview_isolation(env, users):
    assert {c["id"] for c in users["maya"].get("/api/me").json()["cases"]} == {A, R_}
    assert {c["id"] for c in users["nisha"].get("/api/me").json()["cases"]} == {A}
    assert {c["id"] for c in users["kabir"].get("/api/me").json()["cases"]} == {A}
    assert {c["id"] for c in users["leena"].get("/api/me").json()["cases"]} == {B_}
    assert users["nisha"].get(f"/api/cases/{R_}").status_code == 404
    assert users["leena"].get(f"/api/cases/{A}").status_code == 404


def test_authorize_function_matrix(conn):
    assert authz.authorize(conn, "A-PARTNER", "approve", A).role == "partner"
    for who, action, ok in [("A-EDITOR-1", "approve", False), ("A-EDITOR-1", "edit", True), ("A-REVIEWER", "edit", False), ("A-REVIEWER", "comment", True),
                            ("A-REVIEWER", "branch", False), ("A-REVIEWER", "merge", False), ("A-EDITOR-1", "manage_members", False)]:
        if ok:
            authz.authorize(conn, who, action, A)
        else:
            with pytest.raises(authz.Forbidden):
                authz.authorize(conn, who, action, A)
    with pytest.raises(authz.NotFound):
        authz.authorize(conn, "A-EDITOR-2", "read", R_)
    with pytest.raises(authz.NotFound):
        authz.authorize(conn, "B-MEMBER", "read", A)


def test_cross_firm_membership_row_alone_is_not_enough(conn):
    """Defense in depth: a stray 'editor' membership of a firm-B user on a firm-A case is still refused."""
    conn.execute("INSERT INTO memberships(user_id,case_id,role,granted_at) VALUES('B-MEMBER',?, 'editor', 1)", (A,))
    with pytest.raises(authz.NotFound):
        authz.authorize(conn, "B-MEMBER", "read", A)


def test_files_are_encrypted_at_rest_and_originals_unchanged(env):
    import hashlib
    for p in (config.data_dir() / "blobs").glob("*.bin"):
        raw = p.read_bytes()
        assert not raw.startswith(b"%PDF") and not raw.startswith(b"PK") and b"ARAVALI" not in raw
    c = db.connect()
    row = c.execute("SELECT sha256 FROM file_versions v JOIN files f ON f.id=v.file_id WHERE f.name='02_commercial_terms.pdf'").fetchone()
    src = (config.BASE_DIR.parent / "sample_data/sources/02_commercial_terms.pdf").read_bytes()
    assert row["sha256"] == hashlib.sha256(src).hexdigest()


def test_upload_validation(env, users):
    n = users["arjun"]
    def up(name, data, who=n):
        return who.c.post(f"/api/cases/{A}/files", files={"file": (name, data)}, headers=who.h)
    assert up("evil.exe", b"MZ....").status_code == 400
    assert up("fake.pdf", b"not a pdf").status_code == 400
    assert up("fake.docx", b"not a zip").status_code == 400
    assert up("empty.pdf", b"").status_code == 400
    assert up("big.pdf", b"%PDF-" + b"0" * (config.MAX_UPLOAD_BYTES + 10)).status_code == 400
    z = io.BytesIO(); zipfile.ZipFile(z, "w").writestr("x.txt", "hi")
    assert up("zip.docx", z.getvalue()).status_code == 400
    good = (config.BASE_DIR.parent / "sample_data/sources/04_due_diligence_note.pdf").read_bytes()
    assert up("../../etc/passwd.pdf", good).status_code == 200            # path parts are neutralised
    # reviewer and outsiders cannot upload
    assert up("x.pdf", good, users["kabir"]).status_code == 403
    assert users["leena"].c.post(f"/api/cases/{A}/files", files={"file": ("x.pdf", good)}, headers=users["leena"].h).status_code == 404


def test_folders_nested_move_rename_and_no_cross_case(env, users):
    a = users["arjun"]
    f1 = a.post(f"/api/cases/{A}/folders", {"name": "One"}).json()["id"]
    f2 = a.post(f"/api/cases/{A}/folders", {"name": "Two", "parent_id": f1}).json()["id"]
    assert a.post(f"/api/folders/{f1}/move", {"parent_id": f2}).status_code == 400          # no loops
    assert a.post(f"/api/folders/{f2}/rename", {"name": "Renamed"}).status_code == 200
    ra = users["maya"].post(f"/api/cases/{R_}/folders", {"name": "Private"}).json()["id"]
    # Arjun is on the Aravali case too, but a folder id from another case cannot be used as a target in this case
    assert a.post(f"/api/files/{ff(env,'01_acquisition_agreement_v1.docx')}/move", {"parent_id": ra}).status_code == 404
    assert users["nisha"].post(f"/api/folders/{ra}/rename", {"name": "x"}).status_code == 404


def test_invitation_single_use_and_expiry(env, users, conn):
    r = users["maya"].post(f"/api/cases/{A}/invitations", {"email": "leena@iyermenon.example", "role": "invited_reviewer"})
    tok = r.json()["token"]
    assert users["leena"].post("/api/invitations/accept", {"token": "wrong"}).status_code == 400
    assert users["kabir"].post("/api/invitations/accept", {"token": tok}).status_code == 400      # token for another email
    assert users["leena"].post("/api/invitations/accept", {"token": tok}).status_code == 200
    assert users["leena"].post("/api/invitations/accept", {"token": tok}).status_code == 400      # single use
    assert users["leena"].get(f"/api/cases/{A}").status_code == 200                               # now invited to ONE case only
    assert users["leena"].post(f"/api/file-versions/x/download").status_code in (404, 405)
    # expiry
    tok2 = users["maya"].post(f"/api/cases/{A}/invitations", {"email": "kabir@reviewer.example", "role": "invited_reviewer"}).json()["token"]
    clock.advance(config.INVITE_TTL_HOURS * 3600 + 5)
    users["kabir"] = Who(env.client, "kabir")          # old session also expired (12h); sign in again
    assert users["kabir"].post("/api/invitations/accept", {"token": tok2}).status_code == 400
    clock.reset()
    # only partners invite
    assert users["arjun"].post(f"/api/cases/{A}/invitations", {"email": "x@y.example", "role": "editor"}).status_code == 403


def test_remove_member_blocks_old_login_everywhere(env, users):
    n, m = users["nisha"], users["maya"]
    doc = env.ids["agreement_doc"]
    assert n.get(f"/api/branches/{doc[1]}").status_code == 200
    assert m.delete(f"/api/cases/{A}/members/{n.id}").status_code == 200
    # the SAME old session token now fails on every kind of request
    assert n.get(f"/api/branches/{doc[1]}").status_code == 403
    assert n.get(f"/api/branches/{doc[1]}").json()["code"] == "access_revoked"
    assert n.get(f"/api/cases/{A}").status_code == 403
    assert n.get(f"/api/file-versions/{fv(env,'01_acquisition_agreement_v1.docx')}/download").status_code == 403
    assert n.post(f"/api/branches/{doc[1]}/ops", {"op": {"op_id": "op-after-removal-1", "changes": []}}).status_code == 403
    assert n.get("/api/search", params={"q": "liability"}).json() == []
    assert A not in {c["id"] for c in n.get("/api/me").json()["cases"]}


def test_only_partner_changes_roles_and_last_partner_protected(env, users):
    assert users["arjun"].patch(f"/api/cases/{A}/members/{users['nisha'].id}", {"role": "invited_reviewer"}).status_code == 403
    assert users["maya"].patch(f"/api/cases/{A}/members/{users['nisha'].id}", {"role": "invited_reviewer"}).status_code == 200
    assert users["nisha"].post(f"/api/cases/{A}/folders", {"name": "x"}).status_code == 403          # new role applies immediately
    assert users["maya"].patch(f"/api/cases/{A}/members/{users['maya'].id}", {"role": "editor"}).status_code == 400


def test_login_rate_limit_and_bad_token(env):
    for _ in range(8):
        assert env.client.post("/api/login", json={"username": "maya", "password": "nope"}).status_code == 401
    assert env.client.post("/api/login", json={"username": "maya", "password": "nope"}).status_code == 429
    assert env.client.get("/api/me", headers={"Authorization": "Bearer garbage"}).status_code == 401
    assert env.client.get("/api/me").status_code == 401


def test_logout_kills_token(env, users):
    users["arjun"].post("/api/logout")
    assert users["arjun"].get("/api/me").status_code == 401


def test_wrapped_key_bound_to_case(env, conn):
    from app import crypto
    tok = crypto.seal(conn, A, b"secret")
    other = conn.execute("SELECT wrapped_key FROM case_keys WHERE case_id=?", (R_,)).fetchone()["wrapped_key"]
    conn.execute("UPDATE case_keys SET wrapped_key=? WHERE case_id=?", (other, A))   # attacker swaps wrapped keys
    with pytest.raises(ValueError):
        crypto.unseal(conn, A, tok)
