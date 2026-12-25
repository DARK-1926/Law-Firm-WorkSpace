"""The optional real model: blocked by default, sends only the allowed data, and goes through the same reply gate."""
import pytest

from app import ai, db, gemini
from helpers import A
from test_review_safety import block_with


@pytest.fixture
def setup(env, users, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    did, bid, _ = env.ids["agreement_doc"]
    cap = block_with(users["arjun"], bid, "3,000,000")
    body = {"block_id": cap["id"], "start": 0, "end": 10_000, "instruction": "Make it clearer.", "provider": "gemini",
            "quote": "This amount is subject to negotiation and partner review."}
    return bid, body


def allow(users, on=True):
    assert users["maya"].put(f"/api/cases/{A}/ai-services", {"provider": "gemini", "allowed": on}).status_code == 200


def start(users, bid, body):
    r = users["arjun"].post(f"/api/branches/{bid}/ai", body)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def running(rid):
    c = db.connect()
    with db.tx(c):
        c.execute("UPDATE ai_requests SET state='running' WHERE id=?", (rid,))
    c.close()
    ai._inflight.add(rid)


def test_case_text_is_not_sent_unless_a_partner_allows_it(users, setup):
    bid, body = setup
    r = users["arjun"].post(f"/api/branches/{bid}/ai", body)
    assert r.status_code == 403


def test_reply_becomes_a_proposal_and_only_allowed_data_is_sent(users, setup, monkeypatch):
    bid, body = setup
    sent = {}
    monkeypatch.setattr(gemini, "rewrite", lambda s, i, c: sent.update(s=s, i=i, c=c) or "A clearer sentence.")
    allow(users)
    rid = start(users, bid, body)
    running(rid)
    ai.run_gemini(rid)
    d = users["arjun"].get(f"/api/ai/{rid}").json()
    assert d["state"] == "waiting_for_review" and d["proposal"]["text"] == "A clearer sentence." and d["proposal"]["can_apply"]
    assert sent["s"] == body["quote"] and len(sent["c"]) == 2


def test_cancelled_request_discards_the_real_reply(users, setup, monkeypatch):
    bid, body = setup
    allow(users)
    rid = start(users, bid, body)
    running(rid)

    def slow(s, i, c):
        assert users["arjun"].post(f"/api/ai/{rid}/cancel").status_code == 200
        return "Too late."
    monkeypatch.setattr(gemini, "rewrite", slow)
    ai.run_gemini(rid)
    d = users["arjun"].get(f"/api/ai/{rid}").json()
    assert d["state"] == "cancelled" and d["proposal"] is None


def test_policy_turned_off_before_sending_means_nothing_is_sent(users, setup, monkeypatch):
    bid, body = setup
    called = []
    monkeypatch.setattr(gemini, "rewrite", lambda *a: called.append(a) or "x")
    allow(users)
    rid = start(users, bid, body)
    running(rid)
    allow(users, False)
    ai.run_gemini(rid)
    assert not called and users["arjun"].get(f"/api/ai/{rid}").json()["outcome"] == "blocked"


def test_failed_call_is_shown_and_can_be_retried(users, setup, monkeypatch):
    bid, body = setup
    allow(users)
    monkeypatch.setattr(gemini, "rewrite", lambda *a: (_ for _ in ()).throw(OSError("network")))
    rid = start(users, bid, body)
    running(rid)
    ai.run_gemini(rid)
    assert users["arjun"].get(f"/api/ai/{rid}").json()["state"] == "failed"
    assert users["arjun"].post(f"/api/ai/{rid}/retry").status_code == 200


def test_busy_model_falls_back_to_the_second_one(monkeypatch):
    tried = []

    def call(model, prompt):
        tried.append(model)
        if len(tried) == 1:
            raise gemini.urllib.error.HTTPError("u", 503, "busy", None, None)
        return "ok"
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setattr(gemini, "_call", call)
    assert gemini.rewrite("a", "b", []) == "ok" and tried == list(gemini.MODELS)
