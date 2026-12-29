"""Seed / reset:  python -m app.seed --reset
Deletes the database and encrypted blobs, then rebuilds firms, users, memberships, folders, the 8 starting
documents (07 is kept back for the source-replacement check) and editable drafts. Safe to run repeatedly."""
import argparse
import datetime
import hashlib
import json
import shutil
import sys
from pathlib import Path

from . import auth, clock, config, db, files as F, ai, tasks as T

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "sample_data"

PASSWORDS = {  # local TEST passwords only (documented in README)
    "maya": "Demo-Maya-2027!", "arjun": "Demo-Arjun-2027!", "nisha": "Demo-Nisha-2027!",
    "kabir": "Demo-Kabir-2027!", "leena": "Demo-Leena-2027!",
    "priya": "Demo-Priya-2027!",                      # the demo client
}
USERNAME = {"A-PARTNER": "maya", "A-EDITOR-1": "arjun", "A-EDITOR-2": "nisha", "A-REVIEWER": "kabir", "B-MEMBER": "leena"}


def wipe():
    d = config.data_dir()
    for p in list(d.glob("workspace.db*")) + [Path(config.db_path()), Path(config.db_path() + "-wal"), Path(config.db_path() + "-shm")]:
        if p.exists():
            p.unlink()
    shutil.rmtree(d / "blobs", ignore_errors=True)
    (d / "blobs").mkdir(exist_ok=True)
    (d / "master.key").unlink(missing_ok=True) if not __import__("os").environ.get("APP_MASTER_KEY") else None


def verify_pack():
    man = json.loads((SAMPLE / "source_manifest.json").read_text(encoding="utf8"))
    for s in man["logical_source_revisions"]:
        for f in s["files"]:
            h = hashlib.sha256((SAMPLE / f["path"]).read_bytes()).hexdigest()
            if h != f["sha256"]:
                raise SystemExit(f"Hash mismatch for {f['path']}")
    return man


def add_demo_client(conn):
    """The demo client of the Sahyadri case. Safe on a database that already holds work: adds her once, changes nothing else."""
    A = "A-ACQ-001"
    with db.tx(conn):
        case = conn.execute("SELECT client_id FROM cases WHERE id=?", (A,)).fetchone()
        if case is None or conn.execute("SELECT 1 FROM users WHERE username='priya'").fetchone():
            return
        name = conn.execute("SELECT name FROM clients WHERE id=?", (case["client_id"],)).fetchone()["name"]
        conn.execute("INSERT OR IGNORE INTO firms VALUES(?,?)", ("FIRM-CLIENT-SAHYADRI", name + " (client)"))     # never the law firm's row
        conn.execute("INSERT INTO users(id,firm_id,username,name,email,password_hash) VALUES(?,?,?,?,?,?)",
                     ("A-CLIENT-1", "FIRM-CLIENT-SAHYADRI", "priya", "Priya Nair", "priya@sahyadri.example", auth.hash_password(PASSWORDS["priya"])))
        conn.execute("INSERT INTO client_access(user_id,case_id,granted_at) VALUES(?,?,?)", ("A-CLIENT-1", A, clock.now()))


def seed(reset=True):
    clock.reset()
    if reset:
        wipe()
    verify_pack()
    seed_json = json.loads((SAMPLE / "seed_data.json").read_text(encoding="utf8"))
    conn = db.connect()
    db.init_db(conn)
    with db.tx(conn):
        for f in seed_json["firms"]:
            conn.execute("INSERT INTO firms VALUES(?,?)", (f["id"], f["name"]))
        for c in seed_json["clients"]:
            conn.execute("INSERT INTO clients VALUES(?,?,?)", (c["id"], c["firm_id"], c["name"]))
        for m in seed_json["matters"]:
            conn.execute("INSERT INTO cases VALUES(?,?,?,?,?)", (m["id"], m["firm_id"], m["client_id"], m["name"], m["id"]))
        for u in seed_json["users"]:
            un = USERNAME[u["id"]]
            conn.execute("INSERT INTO users(id,firm_id,username,name,email,password_hash) VALUES(?,?,?,?,?,?)",
                         (u["id"], u["firm_id"], un, u["name"], u["email"], auth.hash_password(PASSWORDS[un])))
        for m in seed_json["matter_memberships"]:
            conn.execute("INSERT INTO memberships(user_id,case_id,role,granted_at) VALUES(?,?,?,?)", (m["user_id"], m["matter_id"], m["role"], clock.now()))
    add_demo_client(conn)
    S = SAMPLE / "sources"
    rd = lambda n: (S / n).read_bytes()
    ids = {}
    A, R, Bc = "A-ACQ-001", "A-RESTRICTED-002", "B-MATTER-001"
    fo_agree = F.create_folder(conn, "A-EDITOR-1", A, None, "Agreements")
    fo_support = F.create_folder(conn, "A-EDITOR-1", A, None, "Supporting papers")
    fo_client = F.create_folder(conn, "A-EDITOR-1", A, fo_support, "Client papers")
    plan = [
        ("A-EDITOR-1", A, fo_agree, "01_acquisition_agreement_v1.docx", True),
        ("A-EDITOR-1", A, fo_support, "02_commercial_terms.pdf", True),
        ("A-EDITOR-1", A, fo_client, "03_bilingual_client_note.docx", False),
        ("A-EDITOR-1", A, fo_support, "04_due_diligence_note.pdf", False),
        ("A-EDITOR-1", A, fo_client, "05_requested_amendments.docx", False),
        ("A-EDITOR-1", A, fo_support, "06_closing_checklist.pdf", False),
        ("A-PARTNER", R, None, "08_aravali_restricted_dispute.pdf", False),
        ("B-MEMBER", Bc, None, "09_malabar_supplier_agreement.docx", False),
    ]
    for uid, case, folder, name, rs in plan:
        fid, vid, _ = F.upload_file(conn, uid, case, folder, name, rd(name), review_source=rs)
        ids[name] = {"file_id": fid, "version_id": vid}
    ids["agreement_doc"] = F.import_as_document(conn, "A-EDITOR-1", ids["01_acquisition_agreement_v1.docx"]["file_id"], "Sahyadri acquisition agreement")
    ids["note_doc"] = F.import_as_document(conn, "A-EDITOR-1", ids["03_bilingual_client_note.docx"]["file_id"], "Client note (English/Hindi)")
    ai.add_context(conn, "A-PARTNER", A, "Preserve the confidentiality clause.", "03_bilingual_client_note.docx (client instruction, 18 June 2027)")
    ai.add_context(conn, "A-PARTNER", A, "Keep the liability amount unchanged unless the partner approves a change.", "05_requested_amendments.docx (review requirement)")
    # a few made-up tasks, dated around today, so the case home page has something to show
    who = {r["username"]: r["id"] for r in conn.execute("SELECT id, username FROM users")}
    main = ids["agreement_doc"][1]
    for title, person, days, branch in (
            ("Confirm the effective date with the seller", "arjun", -1, main),
            ("Check the liability cap against the client's instruction", "arjun", 1, main),
            ("Review the confidentiality clause", "maya", 0, main),
            ("Send the client the list of missing papers", "nisha", 3, None)):
        due = (datetime.date.today() + datetime.timedelta(days=days)).isoformat()
        T.create(conn, who["maya"], A, title, who[person], due, branch)
    conn.close()
    return ids


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true", help="delete all data first (default)")
    ap.add_argument("--add-client", action="store_true", help="only add the demo client to the existing database; keeps all work")
    if ap.parse_args().add_client:
        conn = db.connect()
        db.upgrade(conn)
        add_demo_client(conn)
        conn.close()
        print("Demo client added: priya (see README for the password).")
    else:
        seed(True)
        print("Seed complete. Users: maya, arjun, nisha, kabir, leena, priya (see README for passwords).")
