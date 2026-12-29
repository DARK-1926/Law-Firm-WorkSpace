"""Client instructions against a draft. It compares three kinds of value (liability cap, notice period, effective
date) using the same extractor as the review table. It warns; it never decides, blocks or edits anything.

Anything it cannot read safely is reported as "not checked", so that silence never looks like approval."""
import re

from . import clock, crypto, findings as F, visibility as V
from .authz import authorize_resource

# "30 lakh" without a currency: accepted in instructions only, never in the documents (the review table is unchanged)
BARE_AMOUNT = re.compile(r"(?<![\w.,])\d[\d,]*(?:\.\d+)?\s*(?:lakhs?|lacs?|crores?|million)\b", re.I)
CURRENCY_BEFORE = re.compile(r"(?:\bINR|\bRs\.?|₹|\bUSD|\bEUR|\bGBP|[$€£])\s*$", re.I)
CURRENCY_AFTER = re.compile(r"\s*(?:USD|EUR|GBP|SGD|AUD|CAD|CHF|JPY|AED|dollars?|euros?|pounds?|yen|dirhams?|[$€£])", re.I)
# "not exceed", "in no event ... exceed" state a limit; they do not deny the figure
LIMITS = re.compile(r"\bnot\s+(?:to\s+|be\s+)?(?:exceed\w*|more\s+than|less\s+than)\b|\bin\s+no\s+(?:event|case)\b[^.;]{0,40}?\bexceed\w*", re.I)
NEGATION = re.compile(r"\b(?:no|not|never|nor|neither|avoid\w*|reject\w*|refuse\w*|decline\w*|oppose\w*|without|cannot)\b|n['’]t\b", re.I)
# an instruction that names a figure in order to turn it down or move away from it
AGAINST = re.compile(r"\b(?:unacceptable|insufficient|too\s+(?:short|long|low|high)|less\s+than|more\s+than|below|above)\b"
                     r"|\b(?:increase|reduce|decrease|change|raise|lower|move)\w*\b[^.]{0,40}?\bfrom\b", re.I)
# in a draft: a sentence that denies the figure it names
DENIES = re.compile(r"\b(?:is|are|was|be)\s+not\b|\bnot\s+(?:be|take\s+effect|apply)\b|\bno\s+(?:liability\s+cap|notice\s+period)\b", re.I)
# "30 to 60 days" or "1.5 months": the shared extractor would read only one number out of these
RANGE = re.compile(r"\d\s*(?:-|–|—|to|or|and)\s*\d+\s*(?:calendar\s+|business\s+|working\s+)?(?:days?|months?)|\d\.\d+\s*months?|\bhundred\b", re.I)


def _read_instruction(text: str):
    """-> (values that can be checked, True if the instruction also holds a value that cannot)."""
    added = []

    def with_currency(m):
        if CURRENCY_BEFORE.search(m.string[:m.start()]) or CURRENCY_AFTER.match(m.string, m.end()):   # someone else's money
            return m.group(0)
        added.append(m.group(0))
        return "INR " + m.group(0)

    values, skipped = [], False
    for f in F.extract_from_blocks([{"type": "paragraph", "markup": BARE_AMOUNT.sub(with_currency, text)}]):
        rest = LIMITS.sub("", f["sentence"])
        refused = f["label"] != "not_agreed" and (NEGATION.search(rest) or AGAINST.search(rest))
        if refused or f["label"] in ("proposed", "unclear") or _range(f):
            skipped = True
            continue
        asked = f["raw"] or "not agreed"
        if asked.startswith("INR ") and asked[4:] in added:
            asked = asked[4:]                                   # show it as it was written
        values.append({"kind": f["kind"], "norm": f["norm"], "asked": asked})
    return values, skipped


def _range(f) -> bool:
    return f["kind"] == "notice_period" and bool(RANGE.search(f["sentence"]))


def _doubtful(f, wanted, unsettled) -> bool:
    """A value in the draft that cannot be taken as what the draft says."""
    if f["block_id"] in unsettled or f["label"] == "unclear" or _range(f):
        return True
    if f["label"] == "not_agreed":
        return False
    if f["label"] == "proposed" and f["norm"] == wanted:     # only proposed is not the same as agreed
        return True
    return bool(DENIES.search(LIMITS.sub("", f["sentence"])))


def _compare(value, stated, unsettled) -> tuple[str, list]:
    """One wanted value against every value of that kind in the draft."""
    if not stated:
        return "not_found", []
    unclear = [f for f in stated if _doubtful(f, value["norm"], unsettled)]
    wrong = [f for f in stated if f not in unclear and f["norm"] != value["norm"]]
    status, shown = ("differs", wrong) if wrong else ("unclear", unclear) if unclear else ("matches", stated)
    return status, [{"value": f["raw"] or "not agreed", "block_id": f["block_id"]} for f in shown]


def check(conn, case_id, blocks: list[dict], unsettled=(), document_id=None) -> list[dict]:
    """`unsettled`: paragraphs of a review preview whose conflict nobody has decided yet.
    `document_id`: whose draft this is, so that what the client confirmed about THAT document is applied."""
    draft = [{**f, "block_id": blocks[f["block_index"]]["id"]} for f in F.extract_from_blocks(blocks)]
    items = []
    updated = client_updates(conn, case_id, document_id)
    for c in conn.execute("SELECT id, text, source FROM case_context WHERE case_id=? AND deleted_at IS NULL ORDER BY id", (case_id,)):
        base = {"instruction_id": c["id"], "instruction": c["text"], "source": c["source"]}
        values, skipped = _read_instruction(c["text"])
        for v in values:
            u, extra = updated.get((c["id"], v["kind"])), {}
            if u:                                              # the client has since confirmed another value
                v = {**v, "norm": u["norm"], "asked": u["value"]}
                extra = {"updated_by_client": {"at": u["at"], "question_id": u["question_id"], "was": u["was"]}}
            status, found = _compare(v, [f for f in draft if f["kind"] == v["kind"]], unsettled)
            items.append({**base, "kind": v["kind"], "status": status, "asked": v["asked"], "found": found, **extra})
        if skipped or not values:
            items.append({**base, "kind": None, "status": "not_checked", "asked": None, "found": []})
    return items


def all_updates(conn, case_id) -> dict:
    """(instruction id, kind, document id) -> the value the client confirmed last for that document.
    An instruction edited afterwards speaks for itself again."""
    out = {}
    plain = lambda token: crypto.unseal(conn, case_id, token).decode("utf8")
    for r in conn.execute("SELECT u.*, q.document_id FROM client_updates u JOIN client_questions q ON q.id=u.question_id "
                          "JOIN case_context c ON c.id=u.instruction_id AND c.version=u.instruction_version "
                          "WHERE c.case_id=? ORDER BY u.rowid", (case_id,)):
        out[(r["instruction_id"], r["kind"], r["document_id"])] = {
            "norm": plain(r["norm"]), "value": plain(r["value_enc"]), "was": plain(r["was_enc"]),
            "at": r["at"], "question_id": r["question_id"]}
    return out


def client_updates(conn, case_id, document_id) -> dict:
    """(instruction id, kind) -> what the client has confirmed about this one document. A yes about another
    document says nothing about this one."""
    return {(i, k): u for (i, k, d), u in all_updates(conn, case_id).items() if d == document_id}


def record_client_yes(conn, case_id, question_id, blocks, block_id) -> None:
    """Inside the caller's transaction. `blocks`: the whole version the client was asked about, so headings are read too."""
    stated = {}
    for f in F.extract_from_blocks(blocks):
        if blocks[f["block_index"]]["id"] != block_id or f["label"] != "stated" or _range(f):
            continue
        rest = LIMITS.sub("", f["sentence"])            # "shall not exceed" is a limit, not a refusal
        if not (NEGATION.search(rest) or AGAINST.search(rest)):    # a yes to "90 days is too long" is not a yes to 90 days
            stated.setdefault(f["kind"], {})[f["norm"]] = f["raw"]
    document_id = conn.execute("SELECT document_id FROM client_questions WHERE id=?", (question_id,)).fetchone()["document_id"]
    updated = client_updates(conn, case_id, document_id)
    seal = lambda text: crypto.seal(conn, case_id, text.encode("utf8"))
    for c in conn.execute("SELECT id, text, version FROM case_context WHERE case_id=? AND deleted_at IS NULL ORDER BY id", (case_id,)).fetchall():
        values = _read_instruction(c["text"])[0]
        for v in values:
            found = stated.get(v["kind"], {})
            # two figures of one kind, in the paragraph or in the instruction: a person must decide which is meant
            if len(found) != 1 or sum(x["kind"] == v["kind"] for x in values) != 1:
                continue
            (norm, raw), = found.items()
            before = updated.get((c["id"], v["kind"]))
            old_norm, old_value = (before["norm"], before["value"]) if before else (v["norm"], v["asked"])
            if norm != old_norm:                        # the figure itself is sealed like the words around it
                conn.execute("INSERT OR IGNORE INTO client_updates VALUES(?,?,?,?,?,?,?,?)",
                             (question_id, c["id"], c["version"], v["kind"], seal(norm), seal(raw), seal(old_value), clock.now()))


def for_ai(conn, case_id, rows, document_id) -> list[str]:
    """Instruction texts as sent to an AI service: an outdated figure is never sent without its correction."""
    updated = client_updates(conn, case_id, document_id)
    out = []
    for c in rows:
        new = [f"{F.LABELS[k].lower()} {u['value']} (instead of {u['was']})" for (i, k), u in updated.items() if i == c["id"]]
        out.append(c["text"] + (" [The client has since confirmed: " + "; ".join(new) + ".]" if new else ""))
    return out


def for_branch(conn, user_id, branch_id) -> list[dict]:
    from . import revisions as R
    g = authorize_resource(conn, user_id, "read", "branch", branch_id)
    if not V.sees_internal(g.role):                    # the client's instructions are not an outsider's business
        return []
    head = conn.execute("SELECT head_revision_id FROM branches WHERE id=?", (branch_id,)).fetchone()["head_revision_id"]
    document_id = conn.execute("SELECT document_id FROM branches WHERE id=?", (branch_id,)).fetchone()["document_id"]
    return check(conn, g.case_id, R.load_blocks(conn, head), document_id=document_id)
