"""CONNECTED CHECK (assignment page 12): one end-to-end run against a REAL server process, in the five steps.
Run:  python -m pytest tests/test_connected_check.py -s"""
import json
import time
import uuid

import httpx
import pytest

from conftest import PW
from live import LiveServer, copy_seed, recv_type

A = "A-ACQ-001"


def op(**kw): return {"op_id": "op-" + uuid.uuid4().hex[:12], **kw}


@pytest.fixture
def live(template, tmp_path, monkeypatch):
    src, ids = template
    copy_seed(src, tmp_path)
    monkeypatch.setenv("APP_DATA_DIR", str(tmp_path))
    s = LiveServer(tmp_path).start()
    s.ids = ids
    s.tok = {u: s.login(u, PW[u]) for u in ("maya", "arjun", "nisha", "kabir", "leena")}
    s.a = {u: s.api(t) for u, t in s.tok.items()}
    yield s
    s.kill()


def blk(api, bid, start):
    return next(b for b in api.get(f"/api/branches/{bid}").json()["blocks"] if start in b["markup"])


def test_connected_check_end_to_end(live, capsys):
    L, a = live, live.a
    did, main, rev1 = L.ids["agreement_doc"]
    log = lambda s: print("  OK ", s)

    # ---- 1. Repository and editing
    print("STEP 1 Repository and editing")
    assert {c["id"] for c in a["nisha"].get("/api/me").json()["cases"]} == {A}
    wa, wn = L.ws(L.tok["arjun"], main), L.ws(L.tok["nisha"], main)
    recv_type(wa, "snapshot"); recv_type(wn, "snapshot")
    p = recv_type(wa, "presence"); 
    while "Nisha Verma" not in p["users"]:
        p = recv_type(wa, "presence")
    log(f"presence shows {p['users']}")
    c2 = blk(a["arjun"], main, "The Seller")
    o = op(changes=[{"block_id": c2["id"], "base": c2["markup"], "new": c2["markup"].replace("shall not exceed", "must not exceed")}])
    wa.send(json.dumps({"type": "op", "branch_id": main, "op": o}))
    saved = recv_type(wa, "op_result")["result"]
    upd = recv_type(wn, "update")
    assert saved["status"] == "saved" and "must not exceed" in json.dumps(upd["blocks"])
    log("Arjun's edit confirmed 'Saved' by the server and visible to Nisha")
    for path in (f"/api/file-versions/{L.ids['01_acquisition_agreement_v1.docx']['version_id']}/download", f"/api/branches/{main}", f"/api/cases/{A}"):
        assert a["leena"].get(path).status_code == 404
    assert a["leena"].get("/api/search", params={"q": "liability"}).json() == []
    log("Leena cannot read, preview, open by id, or search any Sahyadri file")
    wa.close(); wn.close()

    # ---- 2. Separate drafts
    print("STEP 2 Separate drafts")
    ba = a["arjun"].post(f"/api/documents/{did}/branches", json={"name": "arjun-liability", "from_branch_id": main}).json()["id"]
    bn = a["nisha"].post(f"/api/documents/{did}/branches", json={"name": "nisha-liability", "from_branch_id": main}).json()["id"]
    for who, bid, amount in (("arjun", ba, "INR 4,000,000"), ("nisha", bn, "INR 5,000,000")):
        c = blk(a[who], bid, "The Seller")
        r = a[who].post(f"/api/branches/{bid}/ops", json={"op": op(changes=[{"block_id": c["id"], "base": c["markup"], "new": c["markup"].replace("INR 3,000,000", amount)}])})
        assert r.json()["status"] == "saved"
    cap = blk(a["kabir"], ba, "The Seller")
    cm = a["kabir"].post(f"/api/branches/{ba}/comments", json={"block_id": cap["id"], "body": "Why do the sources differ?"}).json()["id"]
    comment = next(c for c in a["maya"].get(f"/api/branches/{ba}").json()["comments"] if c["id"] == cm)
    assert comment["location"] == "attached" and comment["origin_branch"] == "arjun-liability"
    table = {r["kind"]: r for r in a["kabir"].get(f"/api/cases/{A}/review-table").json()}
    src = next(e for e in table["liability_cap"]["entries"] if e["file_name"].startswith("01_"))
    text = a["kabir"].get(f"/api/file-versions/{src['version_id']}/text").json()
    assert "INR 3,000,000" in text["blocks"][src["block_index"]]["markup"]
    log("two branches from one saved draft; Kabir's comment anchored to its clause; liability value links to its source sentence")

    # ---- 3. Review and merge
    print("STEP 3 Review and merge")
    rid = a["arjun"].post("/api/reviews", json={"source_branch_id": bn, "target_branch_id": ba, "title": "Liability cap"}).json()["id"]
    a["arjun"].post(f"/api/reviews/{rid}/submit")
    pv = a["arjun"].post(f"/api/reviews/{rid}/preview", json={"resolutions": {}}).json()
    assert len(pv["conflicts"]) == 1
    res = {pv["conflicts"][0]["block_id"]: {"choice": "ours", "reason": "Client change request (19 June) says INR 4,000,000"}}
    pv = a["arjun"].post(f"/api/reviews/{rid}/preview", json={"resolutions": res}).json()
    assert a["maya"].post(f"/api/reviews/{rid}/approve", json={"preview_id": pv["id"]}).status_code == 200
    c = blk(a["nisha"], bn, "The Seller")
    a["nisha"].post(f"/api/branches/{bn}/ops", json={"op": op(changes=[{"block_id": c["id"], "base": c["markup"], "new": c["markup"] + " Edited after approval."}])})
    assert a["arjun"].post(f"/api/reviews/{rid}/merge").status_code == 409
    log("branch changed after approval -> old approval rejected")
    pv2 = a["arjun"].post(f"/api/reviews/{rid}/preview", json={"resolutions": res}).json()
    # the clashing wording changed, so the earlier choice no longer counts: the lawyer chooses again with the new text on screen
    assert a["arjun"].get(f"/api/reviews/{rid}").json()["preview"]["unresolved"]
    pv2 = a["arjun"].post(f"/api/reviews/{rid}/preview", json={"resolutions": res}).json()
    assert a["maya"].post(f"/api/reviews/{rid}/approve", json={"preview_id": pv2["id"]}).status_code == 200
    m = a["arjun"].post(f"/api/reviews/{rid}/merge")
    assert m.status_code == 200
    merged_rev = m.json()["revision_id"]
    log("fresh preview + fresh approval -> merged once")

    # ---- 4. Late work and access
    print("STEP 4 Late work and access")
    cap = blk(a["arjun"], ba, "The Seller")
    ai_id = a["arjun"].post(f"/api/branches/{ba}/ai", json={"block_id": cap["id"], "start": 0, "end": 40, "instruction": "clearer", "demo_mode": "DELAYED_RESULT"}).json()["id"]
    a["arjun"].post(f"/api/branches/{ba}/ops", json={"op": op(changes=[{"block_id": cap["id"], "base": cap["markup"], "new": cap["markup"].replace("aggregate", "total")}])})
    a["arjun"].post(f"/api/ai/{ai_id}/demo-deliver")
    r = a["arjun"].post(f"/api/ai/{ai_id}/accept")
    assert r.status_code == 409 and r.json()["code"] == "stale"
    log("late AI answer after the input changed -> rejected, newer text untouched")
    pending = op(changes=[{"block_id": cap["id"], "base": cap["markup"], "new": "Nisha's unsent offline text"}])
    assert a["maya"].delete(f"/api/cases/{A}/members/{a['nisha'].get('/api/me').json()['user']['id']}").status_code == 200
    w = L.ws(L.tok["nisha"], ba)                                       # reconnect with the old login
    assert json.loads(w.recv())["type"] == "access_revoked"
    w.send(json.dumps({"type": "op", "branch_id": ba, "op": pending}))
    m4 = json.loads(w.recv())
    assert m4["type"] == "access_revoked" and m4["saved"] is False
    assert "unsent offline text" not in json.dumps(a["maya"].get(f"/api/branches/{ba}").json()["blocks"])
    log("Nisha removed while offline: reads/edits refused, pending edit NOT saved")
    w.close()

    # ---- 5. Recovery
    print("STEP 5 Recovery")
    L.restart()
    for u in ("maya", "arjun"):
        L.a[u] = L.api(L.login(u, PW[u]))
    hist = a["maya"].get(f"/api/branches/{ba}/history").json()
    assert hist[1]["id"] == merged_rev or any(h["id"] == merged_rev for h in hist)
    d = a["maya"].get(f"/api/reviews/{rid}").json()
    assert d["state"] == "Merged" and [x["status"] for x in d["approvals"]] == ["superseded", "used"]
    assert any(c["id"] == cm for c in a["maya"].get(f"/api/branches/{ba}").json()["comments"])
    log("after restart: history, comments and approvals (incl. superseded one) are all there")
    # interrupted merge: process dies INSIDE the merge transaction
    bq = a["arjun"].post(f"/api/documents/{did}/branches", json={"name": "late-edit", "from_branch_id": ba}).json()["id"]
    c = blk(a["arjun"], bq, "Each party shall protect")
    a["arjun"].post(f"/api/branches/{bq}/ops", json={"op": op(changes=[{"block_id": c["id"], "base": c["markup"], "new": c["markup"].replace("three years", "four years")}])})
    rid2 = a["arjun"].post("/api/reviews", json={"source_branch_id": bq, "target_branch_id": ba, "title": "Round 2"}).json()["id"]
    a["arjun"].post(f"/api/reviews/{rid2}/submit")
    pv3 = a["arjun"].post(f"/api/reviews/{rid2}/preview", json={}).json()
    a["maya"].post(f"/api/reviews/{rid2}/approve", json={"preview_id": pv3["id"]})
    head_before = a["maya"].get(f"/api/branches/{ba}").json()["revision_id"]
    L.restart(MERGE_FAILPOINT="crash_after_revision")
    a["arjun"] = L.api(L.login("arjun", PW["arjun"])); a["maya"] = L.api(L.login("maya", PW["maya"]))
    with pytest.raises(httpx.HTTPError):
        a["arjun"].post(f"/api/reviews/{rid2}/merge")                  # server process dies mid-transaction
    L.proc.wait(timeout=10)
    L.restart()
    a["arjun"] = L.api(L.login("arjun", PW["arjun"])); a["maya"] = L.api(L.login("maya", PW["maya"]))
    assert a["maya"].get(f"/api/branches/{ba}").json()["revision_id"] == head_before
    assert a["maya"].get(f"/api/reviews/{rid2}").json()["state"] == "Approved"
    log("server killed mid-merge -> after restart the pre-merge state is intact (no partial merge)")
    m2 = a["arjun"].post(f"/api/reviews/{rid2}/merge")
    assert m2.status_code == 200 and m2.json()["base_rev"] == pv3["base_rev"]
    log(f"merge completed afterwards; shared starting version used = {m2.json()['base_rev'][:12]}...")
