"""Real server process: restart keeps confirmed work exactly once; edit-to-other-user latency measurement."""
import json
import statistics
import time

import pytest

from app import db
from conftest import PW
from live import LiveServer, copy_seed, recv_type


@pytest.fixture
def live(template, tmp_path, monkeypatch):
    src, ids = template
    copy_seed(src, tmp_path)
    monkeypatch.setenv("APP_DATA_DIR", str(tmp_path))
    s = LiveServer(tmp_path).start()
    s.ids = ids
    yield s
    s.kill()


def _cap_block(api, bid):
    return next(b for b in api.get(f"/api/branches/{bid}").json()["blocks"] if b["markup"].startswith("The Seller"))


def test_confirmed_edit_survives_restart_and_retry_after_restart_is_deduplicated(live):
    did, bid, _ = live.ids["agreement_doc"]
    tok = live.login("arjun", PW["arjun"])
    with live.api(tok) as api:
        b = _cap_block(api, bid)
        op = {"op_id": "op-restart-test-0001", "changes": [{"block_id": b["id"], "base": b["markup"], "new": b["markup"].replace("3,000,000", "3,250,000")}]}
        r1 = api.post(f"/api/branches/{bid}/ops", json={"op": op}).json()          # server saved it; pretend the reply was lost
        assert r1["status"] == "saved" and not r1["duplicate"]
    live.restart()                                                                  # backend restarted
    tok = live.login("arjun", PW["arjun"])
    with live.api(tok) as api:
        assert "3,250,000" in _cap_block(api, bid)["markup"]                        # saved work is still there
        r2 = api.post(f"/api/branches/{bid}/ops", json={"op": op}).json()          # browser retries
        assert r2["duplicate"] is True and r2["revision_id"] == r1["revision_id"]
        hist = api.get(f"/api/branches/{bid}/history").json()
        assert [h["id"] for h in hist].count(r1["revision_id"]) == 1 and len(hist) == 2   # edit + its revision exist once
    c = db.connect()
    assert c.execute("SELECT COUNT(*) c FROM idempotency_keys WHERE key='op-restart-test-0001'").fetchone()["c"] == 1


def test_edit_to_other_user_latency(live):
    did, bid, _ = live.ids["agreement_doc"]
    ta, tn = live.login("arjun", PW["arjun"]), live.login("nisha", PW["nisha"])
    wa, wn = live.ws(ta, bid), live.ws(tn, bid)
    recv_type(wa, "snapshot"); recv_type(wn, "snapshot")
    with live.api(ta) as api:
        b = _cap_block(api, bid)
    samples, text = [], b["markup"]
    for i in range(15):
        new = text + "."
        op = {"op_id": f"op-latency-{i:04d}-xx", "changes": [{"block_id": b["id"], "base": text, "new": new}]}
        t0 = time.perf_counter()
        wa.send(json.dumps({"type": "op", "branch_id": bid, "op": op}))
        recv_type(wn, "update", timeout=5, origin=op["op_id"])
        samples.append((time.perf_counter() - t0) * 1000)
        recv_type(wa, "op_result")
        text = new
    med, p95 = statistics.median(samples), sorted(samples)[int(len(samples) * 0.95) - 1]
    print(f"\nLATENCY edit->other user sees it: median {med:.1f} ms, p95 {p95:.1f} ms, n={len(samples)}")
    assert med < 500
    open(live.data_dir / "latency.txt", "w").write(f"median_ms={med:.1f} p95_ms={p95:.1f} n={len(samples)}")
    wa.close(); wn.close()
