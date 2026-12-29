"""Questions to the client, partner approval of wording, and Matter Pulse.

No state is stored. A question keeps the exact words it was about; an approval keeps the exact words approved. What is
"confirmed" or "reopened" is worked out each time by comparing those words with the official copy, so no way of changing
the text (typing, AI, restore, merge, conflict) can leave a stale label behind."""
import json

from . import authz, blocks as B, clock, crypto, db, instructions as IC, revisions as R
from .authz import NotFound

MAX_TEXT = 500
ANSWERS = ("yes", "no", "clarify")
OFFICIAL = "main"


class Conflict(Exception):
    """The words on the screen, or the question, are no longer what they were. Answered with 409."""


def _seal(conn, case_id, text):
    return crypto.seal(conn, case_id, text.encode("utf8"))


def _open(conn, case_id, token):
    return crypto.unseal(conn, case_id, token).decode("utf8")


def _names(conn):
    return {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM users")}


def _block(blocks, block_id):
    return next((b for b in blocks if b["id"] == block_id), None)


def _words(blocks, block_id):
    b = _block(blocks, block_id)
    return None if b is None else B.plain(b["markup"])


def _on_branch(conn, branch_id, block_id, wording):
    """The branch and its head, after checking the caller is looking at the saved words."""
    br = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
    now = _words(R.load_blocks(conn, br["head_revision_id"]), block_id)
    if now is None:
        raise NotFound()
    if now != wording:
        raise Conflict("This paragraph has changed since you read it. Read it again first.")
    return br


def _questions(conn, case_id):
    """Every question of the case, oldest first, with its answer if it has one."""
    return conn.execute(
        "SELECT q.*, a.answer, a.note_enc, a.answered_at, a.official_revision_id FROM client_questions q "
        "LEFT JOIN client_answers a ON a.question_id=q.id WHERE q.case_id=? ORDER BY q.rowid", (case_id,)).fetchall()


# ------------------------------------------------------------------ the firm's side
def clients(conn, user_id, case_id) -> list[dict]:
    authz.authorize(conn, user_id, "ask_client", case_id)
    return authz.clients(conn, case_id)


def remove_client(conn, user_id, case_id, client_id) -> None:
    with db.tx(conn):
        authz.authorize(conn, user_id, "manage_members", case_id)
        n = conn.execute("UPDATE client_access SET revoked_at=? WHERE user_id=? AND case_id=? AND revoked_at IS NULL",
                         (clock.now(), client_id, case_id)).rowcount
        if not n:
            raise NotFound()
        db.audit(conn, user_id, case_id, "client.remove", "user", client_id)


def ask(conn, user_id, branch_id, block_id, question, wording, client_id) -> str:
    with db.tx(conn):
        g = authz.authorize_resource(conn, user_id, "ask_client", "branch", branch_id)
        br = _on_branch(conn, branch_id, block_id, wording)
        question = (question or "").strip()
        if not question or len(question) > MAX_TEXT:
            raise ValueError(f"Write a question of up to {MAX_TEXT} characters.")
        if not authz.client_has(conn, client_id, g.case_id):
            raise ValueError("That person is not a client of this case.")
        waiting = [q for q in _questions(conn, g.case_id)
                   if (q["document_id"], q["block_id"], q["client_id"]) == (br["document_id"], block_id, client_id)
                   and q["withdrawn_at"] is None and q["answer"] is None]
        if any(_open(conn, g.case_id, q["wording_enc"]) == wording for q in waiting):
            raise ValueError("The client already has a question about these words and has not answered yet.")
        for q in waiting:                                   # about older words: an answer to it would mislead
            conn.execute("UPDATE client_questions SET withdrawn_at=? WHERE id=?", (clock.now(), q["id"]))
        qid = db.new_id("cq")
        conn.execute("INSERT INTO client_questions(id,case_id,document_id,branch_id,block_id,revision_id,client_id,question_enc,wording_enc,asked_by,asked_at) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (qid, g.case_id, br["document_id"], branch_id, block_id, br["head_revision_id"], client_id,
                      _seal(conn, g.case_id, question), _seal(conn, g.case_id, wording), user_id, clock.now()))
        db.audit(conn, user_id, g.case_id, "client.ask", "document", br["document_id"], br["head_revision_id"], question_id=qid, block_id=block_id)
    return qid


def approve_clause(conn, user_id, branch_id, block_id, wording) -> None:
    with db.tx(conn):
        g = authz.authorize_resource(conn, user_id, "approve", "branch", branch_id)
        br = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
        if br["name"] != OFFICIAL:
            raise ValueError("Only wording in the official copy can be approved here. Send other copies for review.")
        br = _on_branch(conn, branch_id, block_id, wording)
        conn.execute("INSERT INTO clause_approvals VALUES(?,?,?,?,?,?,?,?)",
                     (db.new_id("ca"), g.case_id, br["document_id"], block_id, br["head_revision_id"], _seal(conn, g.case_id, wording), user_id, clock.now()))
        db.audit(conn, user_id, g.case_id, "clause.approve", "document", br["document_id"], br["head_revision_id"], block_id=block_id)


# ------------------------------------------------------------------ the client's side
def mine(conn, user_id) -> list[dict]:
    """Only these fields ever leave for a client: their questions, the words asked about, and their own answers."""
    rows = conn.execute(
        "SELECT q.*, a.answer, a.note_enc, a.answered_at, c.name matter, u.name asker FROM client_questions q "
        "JOIN client_access x ON x.user_id=q.client_id AND x.case_id=q.case_id AND x.revoked_at IS NULL "
        "JOIN cases c ON c.id=q.case_id JOIN users u ON u.id=q.asked_by "
        "LEFT JOIN client_answers a ON a.question_id=q.id "
        "WHERE q.client_id=? AND q.withdrawn_at IS NULL ORDER BY q.rowid DESC", (user_id,)).fetchall()
    return [{"id": r["id"], "matter": r["matter"], "question": _open(conn, r["case_id"], r["question_enc"]),
             "wording": _open(conn, r["case_id"], r["wording_enc"]), "asked_by": r["asker"], "asked_at": r["asked_at"],
             "answer": r["answer"], "note": _open(conn, r["case_id"], r["note_enc"]) if r["answer"] else None,
             "answered_at": r["answered_at"]} for r in rows]


def answer(conn, user_id, question_id, value, note) -> None:
    with db.tx(conn):
        q = conn.execute("SELECT * FROM client_questions WHERE id=?", (question_id,)).fetchone()
        if q is None or q["client_id"] != user_id or not authz.client_has(conn, user_id, q["case_id"]):
            raise NotFound()
        if q["withdrawn_at"] is not None:
            raise Conflict("This question was replaced by a newer one. Refresh the page.")
        if conn.execute("SELECT 1 FROM client_answers WHERE question_id=?", (question_id,)).fetchone():
            raise Conflict("This question has already been answered.")
        note = (note or "").strip()
        if value not in ANSWERS or len(note) > MAX_TEXT:
            raise ValueError(f"Choose yes, no or clarification; a note can have up to {MAX_TEXT} characters.")
        if value == "clarify" and not note:
            raise ValueError("Write what is unclear.")
        official = conn.execute("SELECT head_revision_id FROM branches WHERE document_id=? AND name=?", (q["document_id"], OFFICIAL)).fetchone()
        conn.execute("INSERT INTO client_answers VALUES(?,?,?,?,?)",
                     (question_id, value, _seal(conn, q["case_id"], note), clock.now(), official["head_revision_id"]))
        if value == "yes":
            IC.record_client_yes(conn, q["case_id"], question_id, R.load_blocks(conn, q["revision_id"]), q["block_id"])
        db.audit(conn, user_id, q["case_id"], "client.answer", "document", q["document_id"], question_id=question_id)


# ------------------------------------------------------------------ what each clause stands at
class _Official:
    """One document's official copy: its words now, and everything it has held."""

    def __init__(self, conn, branch):
        self.conn, self.branch, self._read = conn, branch, {}
        self.history = [r["id"] for r in conn.execute("SELECT id FROM revisions WHERE branch_id=? ORDER BY rowid", (branch["id"],))]
        self.head = self.blocks(branch["head_revision_id"])

    def blocks(self, revision_id):
        if revision_id not in self._read:
            self._read[revision_id] = R.load_blocks(self.conn, revision_id)
        return self._read[revision_id]

    def held_since(self, revision_id, block_id, wording) -> bool:
        """Did the official copy hold these words at that version or at any later one?"""
        later = self.history[self.history.index(revision_id):] if revision_id in self.history else self.history
        return any(_words(self.blocks(r), block_id) == wording for r in later)


def _approvals(conn, case_id, official, names) -> dict:
    """block id -> the latest approval of its words in the official copy: by an applied review, or given directly."""
    found = []                              # ((version it was given on, after a merge, order), block id, approver, at, words)
    merges = conn.execute(
        "SELECT r.id rid, r.rowid n, r.parent_ids, a.approver_id, a.created_at approved_at, a.preview_id FROM merges m "
        "JOIN approvals a ON a.id=m.approval_id JOIN revisions r ON r.id=m.revision_id WHERE r.branch_id=?", (official.branch["id"],)).fetchall()
    for m in merges:
        before, after = official.blocks(json.loads(m["parent_ids"])[0]), official.blocks(m["rid"])
        p = conn.execute("SELECT conflicts_enc FROM merge_previews WHERE id=?", (m["preview_id"],)).fetchone()
        touched = {c["block_id"] for c in crypto.unseal_json(conn, case_id, p["conflicts_enc"])}
        for block_id in {b["id"] for b in before} | {b["id"] for b in after}:
            if block_id in touched or _words(before, block_id) != _words(after, block_id):
                found.append(((m["n"], 0, 0), block_id, m["approver_id"], m["approved_at"], _words(after, block_id)))
    direct = conn.execute("SELECT a.*, a.rowid k, r.rowid n FROM clause_approvals a JOIN revisions r ON r.id=a.revision_id "
                          "WHERE a.document_id=?", (official.branch["document_id"],)).fetchall()
    for a in direct:                        # ordered by versions, not by the clock: two can share a moment
        found.append(((a["n"], 1, a["k"]), a["block_id"], a["approved_by"], a["approved_at"], _open(conn, case_id, a["wording_enc"])))
    return {block_id: {"by": names.get(who, "?"), "at": at, "wording": words}
            for _, block_id, who, at, words in sorted(found, key=lambda x: x[0])}


def _client_state(conn, case_id, official, block_id, asked, names):
    """(what the client has said about this paragraph, the latest question)"""
    out = {"state": "not_asked", "question_id": None, "question": None, "by": None, "at": None, "note": None, "confirmed_wording": None}
    yes = next((q for q in reversed(asked) if q["answer"] == "yes"), None)
    if yes is not None:
        out["confirmed_wording"] = _open(conn, case_id, yes["wording_enc"])
    if not asked:
        return out, None
    q = asked[-1]
    out.update(question_id=q["id"], question=_open(conn, case_id, q["question_enc"]))
    if q["answer"] is None:
        out["state"] = "waiting"
        return out, q
    out.update(by=names.get(q["client_id"], "?"), at=q["answered_at"], note=_open(conn, case_id, q["note_enc"]) or None)
    if q["answer"] != "yes":
        out["state"] = "declined" if q["answer"] == "no" else "clarify"
    elif _words(official.head, block_id) == out["confirmed_wording"]:
        out["state"] = "confirmed"
    elif official.held_since(q["official_revision_id"], block_id, out["confirmed_wording"]):
        out["state"] = "reopened"
    else:
        out["state"] = "not_in_official"
    return out, q


ASKER_NEXT = {"declined": "reply", "clarify": "reply", "reopened": "ask_again", "not_in_official": "send_for_review"}


def _next(conn, case_id, client, partner, question, differs, names) -> list[dict]:
    step = lambda who_id, action: {"who_id": who_id, "who": names.get(who_id, "?"), "action": action}
    out = []

    def asker(action):              # whoever asked, or the partners if that person can no longer deal with the client
        who = question["asked_by"]
        return [step(w, action) for w in ([who] if authz.may(conn, who, "ask_client", case_id) else authz.partners(conn, case_id))]

    if client["state"] == "waiting":
        out += [step(question["client_id"], "answer")] if authz.client_has(conn, question["client_id"], case_id) else asker("ask_again")
    elif client["state"] in ASKER_NEXT:
        out += asker(ASKER_NEXT[client["state"]])
    if partner["state"] == "reopened" or (client["state"] == "confirmed" and partner["state"] == "not_approved"):
        out += [step(p, "approve") for p in authz.partners(conn, case_id)]
    if differs and not out:                  # against an instruction and nobody is on it: never "settled"
        out.append({"who_id": None, "who": "Legal team", "action": "fix_or_ask"})
    return out


def _rows(conn, case_id) -> list[dict]:
    names = _names(conn)
    asked = {}
    for q in _questions(conn, case_id):
        if q["withdrawn_at"] is None:
            asked.setdefault((q["document_id"], q["block_id"]), []).append(q)
    rows = []
    for d in conn.execute("SELECT * FROM documents WHERE case_id=? ORDER BY title", (case_id,)).fetchall():
        branch = conn.execute("SELECT * FROM branches WHERE document_id=? AND name=?", (d["id"], OFFICIAL)).fetchone()
        if branch is None:
            continue
        official = _Official(conn, branch)
        approved = _approvals(conn, case_id, official, names)
        differs = {}
        for item in IC.check(conn, case_id, official.head, document_id=d["id"]):
            if item["status"] == "differs":
                for block_id in dict.fromkeys(f["block_id"] for f in item["found"]):
                    differs.setdefault(block_id, []).append(item)
        position = {b["id"]: i for i, b in enumerate(official.head)}
        ids = ({b for doc, b in asked if doc == d["id"]} | set(differs)
               | {b for b, a in approved.items() if a["wording"] is not None})           # a removal alone is not listed
        for block_id in sorted(ids, key=lambda b: (position.get(b, len(position)), b)):
            client, question = _client_state(conn, case_id, official, block_id, asked.get((d["id"], block_id), []), names)
            now = _words(official.head, block_id)
            a = approved.get(block_id)
            partner = {"state": "not_approved", "by": None, "at": None, "approved_wording": None} if a is None else \
                      {"state": "approved" if a["wording"] == now else "reopened", "by": a["by"], "at": a["at"], "approved_wording": a["wording"]}
            found = differs.get(block_id, [])
            rows.append({"document_id": d["id"], "document": d["title"], "branch_id": branch["id"], "block_id": block_id, "wording": now,
                         "client": client, "partner": partner, "differs": found,
                         "next": _next(conn, case_id, client, partner, question, found, names)})
    return rows


def pulse(conn, user_id, case_id) -> dict:
    authz.authorize(conn, user_id, "see_internal", case_id)
    rows = _rows(conn, case_id)
    return {"rows": rows, "counts": {
        "waiting_client": sum(r["client"]["state"] == "waiting" for r in rows),
        "confirmed": sum(r["client"]["state"] == "confirmed" for r in rows),
        "reopened": sum("reopened" in (r["client"]["state"], r["partner"]["state"]) for r in rows),
        "differs": sum(bool(r["differs"]) for r in rows)}}


SENTENCE = {"reply": "The client has answered. Reply to them.", "ask_again": "Confirmed wording has changed. Ask the client again.",
            "send_for_review": "The client confirmed wording that is not in the official copy. Send it for approval.",
            "approve": "Wording is waiting for your approval as partner."}


def for_user(conn, user_id, case_id) -> list[dict]:
    """The Pulse steps with this person's name on them, one line per paragraph. Called only for firm members."""
    items = []
    for r in _rows(conn, case_id):
        steps = [n for n in r["next"] if n["who_id"] == user_id and n["action"] in SENTENCE]
        if not steps:
            continue
        times = [r["client"]["at"], r["partner"]["at"]]
        head = conn.execute("SELECT r.created_at FROM branches b JOIN revisions r ON r.id=b.head_revision_id WHERE b.id=?", (r["branch_id"],)).fetchone()
        text = " ".join(SENTENCE[n["action"]] for n in steps)
        if r["wording"] is None and any(n["action"] in ("ask_again", "approve") for n in steps):
            text = "A paragraph with a recorded decision was removed from the official copy. Check that this was meant."
        items.append({"kind": "clause", "branch_id": r["branch_id"], "block_id": r["block_id"], "by": r["document"],
                      "text": text, "ts": max([t for t in times if t] + [head["created_at"]]),
                      "comment_id": None, "review_id": None})
    return items


# ------------------------------------------------------------------ the story of one paragraph
def story_entries(conn, case_id, document_id, block_id, names, copies) -> list[dict]:
    """Who asked the client what, and what they answered. The caller has already checked that this is a firm member."""
    out = []
    for q in _questions(conn, case_id):
        if (q["document_id"], q["block_id"]) != (document_id, block_id):
            continue
        base = {"copy": copies.get(q["branch_id"], "?"), "before": None, "after": _open(conn, case_id, q["wording_enc"]),
                "direct": False, "review": None, "diff": []}
        out.append({**base, "kind": "client_asked", "by": names.get(q["asked_by"], "?"), "at": q["asked_at"],
                    "reason": [_open(conn, case_id, q["question_enc"])]})
        if q["answer"]:
            note = _open(conn, case_id, q["note_enc"])
            out.append({**base, "kind": "client_answered", "by": names.get(q["client_id"], "?"), "at": q["answered_at"],
                        "reason": [q["answer"]] + ([note] if note else [])})
    return out
