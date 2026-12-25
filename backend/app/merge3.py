"""Three-way merge. One generic diff3 over token lists is used for (a) words inside a block and
(b) the order of block ids. Adjacent edits with no unchanged token between them are a conflict
(same as classic diff3, see Khanna/Kunal/Pierce FSTTCS 2007)."""
import difflib
import re

from . import blocks as B

TOKEN_RE = re.compile(r"</?[bi]>|[^\s<]+\s*|\s+|<")


def tokenize(markup: str) -> list[str]:
    return TOKEN_RE.findall(markup)


def _map(base, other):
    m = {}
    sm = difflib.SequenceMatcher(None, base, other, autojunk=False)
    for blk in sm.get_matching_blocks():
        for k in range(blk.size):
            m[blk.a + k] = blk.b + k
    return m


def diff3(base, a, b):
    """Returns list of ('ok', tokens) / ('conflict', a_tokens, b_tokens)."""
    ma, mb = _map(base, a), _map(base, b)
    sync = [i for i in range(len(base)) if i in ma and i in mb]
    # keep a monotonic chain (matching blocks are monotonic already per side)
    chunks, pi, pa, pb = [], -1, -1, -1
    for i in sync + [len(base)]:
        ja, jb = (ma[i], mb[i]) if i < len(base) else (len(a), len(b))
        bseg, aseg, bseg2 = base[pi + 1:i], a[pa + 1:ja], b[pb + 1:jb]
        if aseg == bseg:
            res = ("ok", bseg2)
        elif bseg2 == bseg:
            res = ("ok", aseg)
        elif aseg == bseg2:
            res = ("ok", aseg)
        else:
            res = ("conflict", aseg, bseg2)
        chunks.append(res)
        if i < len(base):
            chunks.append(("ok", [base[i]]))
        pi, pa, pb = i, ja, jb
    return chunks


_MONTH = (r"(?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec"
          r"|जनवरी|फ़रवरी|फरवरी|मार्च|अप्रैल|मई|जून|जुलाई|अगस्त|सितंबर|सितम्बर|अक्टूबर|अक्तूबर|नवंबर|नवम्बर|दिसंबर|दिसम्बर)\.?")
# phrases that mean one value: half of each person's change would be a value nobody wrote
VALUE_RE = re.compile(
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+(?:day\s+of\s+|of\s+)?{_MONTH},?\s+\d{{4}}|{_MONTH}\s+\d{{1,2}},?\s+\d{{4}}|\d{{1,4}}[-/.]\d{{1,2}}[-/.]\d{{1,4}}"
    r"|(?:INR|Rs\.?|USD|\u20b9|\$)\s*\d[\d,]*(?:\.\d+)?(?:\s*(?:lakhs?|crores?|million|billion))?"
    r"|\d+\s+(?:(?:calendar|business|working)\s+)?(?:days?|weeks?|months?|years?)", re.I)


def _both_change_one_value(base: str, ours: str, theirs: str) -> bool:
    bt = tokenize(base)
    at = [0]
    for t in bt:
        at.append(at[-1] + len(t))

    def changes(side):
        st = tokenize(side)
        ops = difflib.SequenceMatcher(None, bt, st, autojunk=False).get_opcodes()
        return [(at[i1], at[i2], tuple(st[j1:j2])) for tag, i1, i2, j1, j2 in ops if tag != "equal"]

    a, b = changes(ours), changes(theirs)
    for m in VALUE_RE.finditer(base):
        inside = lambda cs: {c for c in cs if (c[0] < m.end() and c[1] > m.start()) or (c[0] == c[1] and m.start() < c[0] < m.end())}
        x, y = inside(a), inside(b)
        if x and y and x != y:
            return True
    return False


def merge_text(base: str, ours: str, theirs: str):
    """Returns (merged_markup, conflict: bool)."""
    if ours == theirs:
        return ours, False
    if base == ours:
        return theirs, False
    if base == theirs:
        return ours, False
    if _both_change_one_value(base, ours, theirs):
        return ours, True
    out = []
    for ch in diff3(tokenize(base), tokenize(ours), tokenize(theirs)):
        if ch[0] == "conflict":
            return ours, True
        out += ch[1]
    merged = "".join(out)
    if not B.balanced(merged):
        return ours, True
    return merged, False


def _scalar(base, a, b):
    if a == b: return a, False
    if base == a: return b, False
    if base == b: return a, False
    return a, True


def _moved(base_ids, side_ids):
    """Ids that changed place relative to the others (not merely shifted by additions or deletions)."""
    a = [i for i in base_ids if i in set(side_ids)]
    b = [i for i in side_ids if i in set(base_ids)]
    keep = set()
    for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        keep.update(a[m.a:m.a + m.size])
    return set(a) - keep


def _merge_order(base, ours, theirs, content, present, warnings):
    """Start from the target's order, then place what the source added or moved after the same neighbour."""
    mine, yours = _moved(base, ours), _moved(base, theirs)
    before = lambda side, i: next((p for p in reversed(side[:side.index(i)]) if p in set(base)), None)
    if any(before(ours, i) != before(theirs, i) for i in mine & yours):
        warnings.append("Both branches moved the same paragraph to different places; the target branch position was kept.")
    order = [i for i in ours if i in content]
    pending = [i for i in theirs if i in content and (i not in order or (i in yours and i not in mine))]
    order = [i for i in order if i not in pending]
    known = set(base) | set(theirs)
    for i in pending:
        pred = next((p for p in reversed(theirs[:theirs.index(i)]) if p in order), None)
        at = order.index(pred) + 1 if pred else 0
        while at < len(order) and order[at] not in known:      # keep what the target itself added at this spot first
            at += 1
        order.insert(at, i)
    order += [i for i in present if i not in order]
    return order


def merge_documents(base: list[dict], ours: list[dict], theirs: list[dict]) -> dict:
    """Clause-level three-way merge by stable block id. Returns
    {'blocks': merged (conflicts hold OURS text as placeholder), 'conflicts': [...], 'warnings': [...], 'auto_merged': [ids]}"""
    bm, om, tm = ({x["id"]: x for x in l} for l in (base, ours, theirs))
    conflicts, warnings, auto, content = [], [], [], {}
    present = []
    ids = lambda l: [x["id"] for x in l]
    moved_ours, moved_theirs = _moved(ids(base), ids(ours)), _moved(ids(base), ids(theirs))
    for bid in dict.fromkeys([x["id"] for x in ours] + [x["id"] for x in theirs] + [x["id"] for x in base]):
        bb, ob, tb = bm.get(bid), om.get(bid), tm.get(bid)
        same = lambda x, y: (x is None and y is None) or (x is not None and y is not None and (x["type"], x.get("level", 0), x["markup"]) == (y["type"], y.get("level", 0), y["markup"]))
        if bb is None:                        # added on one or both sides
            if ob is not None and tb is not None and not same(ob, tb):
                conflicts.append({"block_id": bid, "kind": "both_added_differently", "base": None, "ours": ob, "theirs": tb})
                content[bid] = ob
            else:
                content[bid] = ob or tb
            present.append(bid); continue
        if ob is None and tb is None:
            continue                          # deleted on both
        if ob is None or tb is None:          # deleted on one side
            other = ob or tb
            moved = bid in (moved_ours if ob is not None else moved_theirs)
            if same(other, bb) and not moved:
                continue                      # other side untouched -> deletion wins
            conflicts.append({"block_id": bid, "kind": "move_vs_delete" if same(other, bb) else "edit_vs_delete", "base": bb, "ours": ob, "theirs": tb})
            content[bid] = ob if ob is not None else tb
            present.append(bid); continue
        if same(ob, tb):
            content[bid] = ob
        elif same(ob, bb):
            content[bid] = tb
        elif same(tb, bb):
            content[bid] = ob
        else:
            mk, c1 = merge_text(bb["markup"], ob["markup"], tb["markup"])
            ty, c2 = _scalar((bb["type"], bb.get("level", 0)), (ob["type"], ob.get("level", 0)), (tb["type"], tb.get("level", 0)))
            if c1 or c2:
                conflicts.append({"block_id": bid, "kind": "both_edited" if c1 else "format", "base": bb, "ours": ob, "theirs": tb})
                content[bid] = ob
            else:
                content[bid] = {"id": bid, "type": ty[0], "level": ty[1], "markup": mk}
                auto.append(bid)
        present.append(bid)
    def places(side):                      # where this side added paragraphs: after which starting paragraph
        found, last = set(), None
        for x in side:
            if x["id"] in bm:
                last = x["id"]
            elif not (x["id"] in om and x["id"] in tm):
                found.add(last)
        return found
    if places(ours) & places(theirs):
        warnings.append("Both branches added a paragraph in the same place. Both are kept: read them and check they do not contradict each other.")
    final = _merge_order([x["id"] for x in base], [x["id"] for x in ours], [x["id"] for x in theirs], content, present, warnings)
    merged = [dict(content[i]) for i in final]
    return {"blocks": merged, "conflicts": conflicts, "warnings": warnings, "auto_merged": auto}
