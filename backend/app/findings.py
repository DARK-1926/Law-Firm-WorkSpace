"""Generic extraction of effective date / liability cap / notice period from SOURCE text, the review table,
corrections, and the 'which references survive a replacement source' check. No sample-specific values."""
import datetime
import re
from decimal import Decimal

from . import blocks as B, clock, crypto, db, revisions as R, visibility as V

MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
MON = "|".join(m + "|" + m[:3] for m in MONTHS.split("|")) + "|Sept"
DATE_RES = [   # 15 June 2027, 15th June 2027 | June 15, 2027 | 15/06/2027 (day first) | 2027-06-15
    re.compile(rf"\b(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<m>{MON})\b\.?,?\s+(?P<y>\d{{4}})\b", re.I),
    re.compile(rf"\b(?P<m>{MON})\b\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<y>\d{{4}})\b", re.I),
    re.compile(r"\b(?P<d>\d{1,2})[/.](?P<m>\d{1,2})[/.](?P<y>\d{4})\b"),
    re.compile(r"\b(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})\b"),
]
SCALE = {"thousand": 10**3, "lakh": 10**5, "lakhs": 10**5, "lac": 10**5, "lacs": 10**5, "million": 10**6, "crore": 10**7, "crores": 10**7, "billion": 10**9}
AMT_RE = re.compile(r"(?:\bINR|\bRs\.?|₹)\s*(?P<n>\d[\d,]*(?:\.\d+)?)(?:\s*(?P<scale>thousand|lakhs?|lacs?|million|crores?|billion)\b)?", re.I)
_ONES = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
WORDS = {w: i + 1 for i, w in enumerate(_ONES)}
WORDS.update({t: (i + 2) * 10 for i, t in enumerate(_TENS)})
WORDS.update({f"{t}-{o}": (i + 2) * 10 + j + 1 for i, t in enumerate(_TENS) for j, o in enumerate(_ONES[:9])})
_NUM = r"(?:(?P<w>" + "|".join(sorted(WORDS, key=len, reverse=True)) + r")\b\s*(?:\((?P<wn>\d+)\))?|(?P<n>\d+))"
_PERIOD = _NUM + r"[\s-]*(?:calendar\s+|business\s+|working\s+)?(?P<unit>days?|months?)\b['’]?"
NOTICE_RES = [   # "30 days' notice" | "90 days prior written notice" | "notice period of 30 days" | "written notice of at least 30 days"
    re.compile(_PERIOD + r"\s*(?:of\s+)?(?:(?:prior|advance)\s+)?(?:written\s+)?notice\b", re.I),
    re.compile(r"\bnotice(?:\s+period)?\s+(?:of|is|shall be|will be|:)\s*(?:at least\s+|not less than\s+|a minimum of\s+)?" + _PERIOD, re.I),
    re.compile(r"\bnotice period\b[^.]{0,60}?" + _PERIOD, re.I),
    re.compile(r"\bterminat\w*[^.]{0,80}?\bnotice\b[^.]{0,40}?" + _PERIOD, re.I),
    re.compile(r"\bnotice\b[^.]{0,60}?(?:at least|not less than|no less than|a minimum of)\s+" + _PERIOD, re.I),   # "notice must be given at least 30 days before"
    re.compile(r"\bnotice\b[^.]{0,60}?" + _PERIOD + r"[^.]{0,30}?\b(?:before|prior to)\b[^.]{0,40}?\bterminat", re.I),
]


def find_dates(sent):
    """-> [(text, iso date)] with no overlaps."""
    out, taken = [], []
    for rx in DATE_RES:
        for m in rx.finditer(sent):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            mm = m.group("m")
            month = int(mm) if mm.isdigit() else [x[:3].lower() for x in MONTHS.split("|")].index(mm[:3].lower()) + 1
            if not (1 <= month <= 12 and 1 <= int(m.group("d")) <= 31):
                continue
            taken.append(m.span())
            out.append((m.group(0), f"{int(m.group('y')):04d}-{month:02d}-{int(m.group('d')):02d}"))
    return out


def amount_of(m):
    value = Decimal(m.group("n").replace(",", "")) * SCALE.get((m.group("scale") or "").lower(), 1)   # a float overflows on absurd figures
    return str(int(value.to_integral_value()))


def find_notice(sent):
    """-> (text, normalised) for a number that is clearly a notice period, else None."""
    # "within 45 days of notice of an invoice" is a time limit, not a notice period ("30 days of notice of termination" still is)
    sent = re.sub(r"\b(days?|months?)\s+of\s+(?:receiving\s+)?notice\s+of\s+(?!(?:\w+\s+)?terminat)", r"\1 after ", sent, flags=re.I)
    for rx in NOTICE_RES:
        m = rx.search(sent)
        if m:
            n = m.group("n") or m.group("wn") or str(WORDS[m.group("w").lower()])
            if m.group("unit").lower().startswith("month"):
                return f"{n} months", f"{n} months"
            return f"{n} days", n
    return None


NOT_AGREED = re.compile(r"\b(no\b.{0,40}\b(agreed|decided|specified)|not\s+(yet\s+)?(been\s+)?(agreed|decided|specified)|undecided|not\s+included)\b", re.I)
HINDI_NOT_DECIDED = re.compile(r"तय\s+नहीं")
KINDS = ("effective_date", "liability_cap", "notice_period")
LABELS = {"effective_date": "Effective date", "liability_cap": "Liability cap", "notice_period": "Notice period"}


def _norm_date(m):
    return f"{int(m.group(3)):04d}-{MONTHS.split('|').index(m.group(2)) + 1:02d}-{int(m.group(1)):02d}"


def _exists(iso: str) -> bool:
    try:
        datetime.date.fromisoformat(iso)
        return True
    except ValueError:
        return False


def extract_from_blocks(blocks: list[dict]):
    """Returns list of dicts: kind, block_index, start, end, raw, norm, label, sentence."""
    out = []
    prev_heading = ""
    for bi, b in enumerate(blocks):
        text = B.plain(b["markup"])
        if b["type"] in ("heading", "title"):
            prev_heading = text.lower()
            continue
        for s, e, sent in B.sentences(text):
            low = sent.lower()
            proposed = "propos" in low or "propos" in prev_heading
            label = "proposed" if proposed else "stated"
            amounts = {amount_of(m): m for m in AMT_RE.finditer(sent)}
            if "effective" in low or "takes effect" in low or "commence" in low:
                dates = find_dates(sent)
                real = [d for d in dates if _exists(d[1])]
                if len(dates) == 1 and real:
                    out.append(dict(kind="effective_date", block_index=bi, start=s, end=e, raw=dates[0][0], norm=dates[0][1], label=label, sentence=sent))
                elif dates:      # several dates, or an impossible one: show it for a person to read, never guess
                    why = "Several dates, read the sentence: " if len(dates) > 1 else "Not a real date, check the source: "
                    out.append(dict(kind="effective_date", block_index=bi, start=s, end=e, raw=why + " / ".join(d[0] for d in dates),
                                    norm="unclear: " + " / ".join(d[1] for d in dates), label="unclear", sentence=sent))
            if "premium" in low:                            # "liability insurance premium" is a price, not a cap
                amounts = {}
            if "liability" in low and len(amounts) == 1:
                value, m = next(iter(amounts.items()))
                raw = m.group(0) if m.group("scale") else "INR " + m.group("n")
                out.append(dict(kind="liability_cap", block_index=bi, start=s, end=e, raw=raw, norm=value, label=label, sentence=sent))
            elif "liability" in low and len(amounts) > 1:
                found = [m.group(0) for m in amounts.values()]
                out.append(dict(kind="liability_cap", block_index=bi, start=s, end=e, raw="Several amounts, read the sentence: " + " / ".join(found),
                                norm="unclear: " + " / ".join(sorted(amounts)), label="unclear", sentence=sent))
            if "notice" in low or "सूचना" in sent:
                found = find_notice(sent)
                if found:
                    out.append(dict(kind="notice_period", block_index=bi, start=s, end=e, raw=found[0], norm=found[1], label=label, sentence=sent))
                elif NOT_AGREED.search(sent) or HINDI_NOT_DECIDED.search(sent):
                    out.append(dict(kind="notice_period", block_index=bi, start=s, end=e, raw=None, norm=None, label="not_agreed", sentence=sent))
    return out


def store_for_version(conn, case_id, version_id, blocks):
    conn.execute("DELETE FROM findings WHERE source_version_id=?", (version_id,))  # extraction is derived data; originals untouched
    for f in extract_from_blocks(blocks):
        conn.execute('INSERT INTO findings(id,case_id,source_version_id,block_index,start,"end",kind,raw_value,norm_value,label,sentence) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                     (db.new_id("fd"), case_id, version_id, f["block_index"], f["start"], f["end"], f["kind"], f["raw"], f["norm"], f["label"], f["sentence"]))


def source_state(conn, case_id, version_row, file_row):
    """-> (badge, available).  badge: None | 'Older version' | 'Source unavailable'."""
    from . import config
    ok = (config.data_dir() / "blobs" / version_row["blob_name"]).exists()
    if ok:
        try:
            crypto.unseal(conn, case_id, version_row["extracted_enc"])
        except Exception:
            ok = False
    if not ok:
        return "Source unavailable", False
    latest = conn.execute("SELECT MAX(version_no) m FROM file_versions WHERE file_id=?", (file_row["id"],)).fetchone()["m"]
    if version_row["version_no"] != latest or file_row["archived_at"] is not None:
        return "Older version", True
    return None, True


def build_review_table(conn, case_id) -> list[dict]:
    rows = []
    for kind in KINDS:
        entries, missing_in = [], []
        files = conn.execute("SELECT * FROM files WHERE case_id=? AND review_source=1 ORDER BY name", (case_id,)).fetchall()
        for f in files:
            vers = conn.execute("SELECT * FROM file_versions WHERE file_id=? ORDER BY version_no", (f["id"],)).fetchall()
            latest = vers[-1]["id"] if vers else None
            for v in vers:
                badge, avail = source_state(conn, case_id, v, f)
                fs = conn.execute("SELECT * FROM findings WHERE source_version_id=? AND kind=? ORDER BY block_index", (v["id"], kind)).fetchall()
                if not fs and v["id"] == latest:
                    missing_in.append(f"{f['name']} (version {v['version_no']})")
                for x in fs:
                    entries.append({"source": "document", "finding_id": x["id"], "file_id": f["id"], "file_name": f["name"],
                                    "version_id": v["id"], "version_no": v["version_no"], "badge": badge, "available": avail,
                                    "current": v["id"] == latest, "value": x["raw_value"], "norm": x["norm_value"], "label": x["label"],
                                    "sentence": x["sentence"] if avail else None, "block_index": x["block_index"], "start": x["start"], "end": x["end"],
                                    "supplied_by": f"{f['name']} v{v['version_no']}", "approved": False})
        for c in conn.execute("SELECT * FROM finding_corrections WHERE case_id=? AND kind=? ORDER BY created_at", (case_id, kind)):
            a = conn.execute("SELECT name FROM users WHERE id=?", (c["author_id"],)).fetchone()
            pc = conn.execute("SELECT name FROM users WHERE id=?", (c["partner_confirmed_by"],)).fetchone() if c["partner_confirmed_by"] else None
            entries.append({"source": "correction", "correction_id": c["id"], "value": c["value"], "note": c["note"],
                            "label": "Lawyer correction" + (" - confirmed by partner " + pc["name"] if pc else " (not approved)"),
                            "supplied_by": a["name"] if a else "?", "approved": bool(pc), "current": True, "badge": None})
        doc_cur = [e for e in entries if e["source"] == "document" and e["current"]]
        cur_vals = {e["norm"] for e in doc_cur if e["norm"] is not None}
        says_not_agreed = any(e["norm"] is None for e in doc_cur)      # "not agreed" is a position too, not a missing value
        if len(cur_vals) > 1 or (cur_vals and says_not_agreed):
            status = "Different values - needs review" + (" (a source says not agreed)" if says_not_agreed else "")
        elif cur_vals and {"stated", "proposed"} <= {e["label"] for e in doc_cur}:
            status = "Same value, but one source only calls it proposed - needs review"
        elif len(cur_vals) == 1 and len({e["file_id"] for e in doc_cur if e["norm"] is not None}) > 1:
            status = "Same value in all sources"
        elif len(cur_vals) == 1:
            status = "Single source - not cross-checked"
        else:
            status = "Unknown - not agreed or not found (never shown as 0 days)"
        rows.append({"kind": kind, "label": LABELS[kind], "status": status, "entries": entries,
                     "missing_in": missing_in, "has_correction": any(e["source"] == "correction" for e in entries)})
    return rows


def reference_check(conn, case_id, file_id, role) -> dict:
    """After a replacement source arrives: for each finding on an older version, say whether the same
    value is still present in the newest version. Matches on kind + value (block ids are unrelated)."""
    vers = conn.execute("SELECT * FROM file_versions WHERE file_id=? ORDER BY version_no", (file_id,)).fetchall()
    if len(vers) < 2:
        return {"findings": [], "comments": []}
    new = vers[-1]
    newf = conn.execute("SELECT kind,norm_value,raw_value,sentence FROM findings WHERE source_version_id=?", (new["id"],)).fetchall()
    res = []
    for v in vers[:-1]:
        for x in conn.execute("SELECT * FROM findings WHERE source_version_id=?", (v["id"],)):
            same = [n for n in newf if n["kind"] == x["kind"] and n["norm_value"] == x["norm_value"]]
            diff = [n for n in newf if n["kind"] == x["kind"]]
            if same:
                st, why = "valid", f"Same value still present in version {new['version_no']}"
            elif diff:
                st, why = "needs_review", f"Value changed in version {new['version_no']}: {diff[0]['raw_value'] or 'not agreed'}"
            else:
                st, why = "needs_review", f"Not found in version {new['version_no']}"
            res.append({"finding_id": x["id"], "kind": x["kind"], "old_version": v["version_no"], "old_value": x["raw_value"], "status": st, "why": why})
    new_blocks = crypto.unseal_json(conn, case_id, new["extracted_enc"])["blocks"]
    new_text = " ".join(B.plain(b["markup"]) for b in new_blocks)
    cm = []
    for c in conn.execute("SELECT c.* FROM comments c JOIN documents d ON d.id=c.document_id WHERE c.case_id=? AND d.file_id=? AND c.parent_id IS NULL", (case_id, file_id)):
        if c["internal"] and not V.sees_internal(role):
            continue
        present = bool(c["quote"]) and c["quote"] in new_text
        then = next((b for b in R.load_blocks(conn, c["revision_id"]) if b["id"] == c["block_id"]), None) if c["revision_id"] else None
        if present and then is not None:
            old_text = B.plain(then["markup"])
            at = old_text.find(c["quote"])
            now = {x for _, _, x in B.sentences(new_text)}
            present = at < 0 or all(x in now for a, b, x in B.sentences(old_text) if a < at + len(c["quote"]) and b > at)
        cm.append({"comment_id": c["id"], "quote": c["quote"], "status": "valid" if present else "needs_review",
                   "why": f"The commented sentence is unchanged in version {new['version_no']}" if present else f"The commented sentence changed or is gone in version {new['version_no']}"})
    return {"findings": res, "comments": cm}


def add_correction(conn, case_id, kind, value, note, user_id):
    v = value.strip()
    if kind not in KINDS or not v:
        raise ValueError("Write the corrected value.")
    if not re.search(r"\d", v) and not (kind == "notice_period" and re.search(r"not\s+(yet\s+)?agreed|not\s+decided", v, re.I)):
        raise ValueError("The corrected value needs a number" + (" (or 'not agreed')." if kind == "notice_period" else "."))
    cid = db.new_id("fc")
    conn.execute("INSERT INTO finding_corrections(id,case_id,kind,value,note,author_id,created_at) VALUES(?,?,?,?,?,?,?)",
                 (cid, case_id, kind, value.strip()[:200], note[:500], user_id, clock.now()))
    return cid
