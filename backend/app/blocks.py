"""Block model + inline markup + DOCX/PDF import/export.

A document = ordered list of blocks: {"id","type","level","markup"}.
type: title | heading | paragraph | bullet | number.  markup: text with ONLY <b>,<i>,</b>,</i> tags;
literal & < > are escaped (&amp; &lt; &gt;).  Tags are atomic tokens for merging (merge3.tokenize)."""
import hashlib
import html
import io
import json
import re

from . import db

TAG_RE = re.compile(r"</?(b|i)>")


def esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def plain(markup: str) -> str:
    return html.unescape(TAG_RE.sub("", markup))


def balanced(markup: str) -> bool:
    """Tags must nest properly and contain only b/i; no stray angle brackets."""
    stack = []
    for m in re.finditer(r"<[^>]*>|<|>", markup):
        t = m.group(0)
        mt = re.fullmatch(r"<(/?)(b|i)>", t)
        if not mt:
            return False
        if mt.group(1) == "":
            stack.append(mt.group(2))
        else:
            if not stack or stack.pop() != mt.group(2):
                return False
    return not stack


def runs_to_markup(runs) -> str:
    """runs: iterable of (text, bold, italic). Adjacent identical formatting is joined."""
    out, cur = [], None
    for text, b, i in runs:
        if not text:
            continue
        key = (bool(b), bool(i))
        if cur and cur[0] == key:
            cur[1].append(text)
        else:
            cur = (key, [text])
            out.append(cur)
    s = ""
    for (b, i), texts in out:
        t = esc("".join(texts))
        if b:
            t = f"<b>{t}</b>"
        if i:
            t = f"<i>{t}</i>"
        s += t
    return s


def markup_to_runs(markup: str):
    runs, b, i = [], False, False
    for part in re.split(r"(</?[bi]>)", markup):
        if part == "<b>": b = True
        elif part == "</b>": b = False
        elif part == "<i>": i = True
        elif part == "</i>": i = False
        elif part:
            runs.append((html.unescape(part), b, i))
    return runs


def new_block(btype: str, markup: str, level: int = 0) -> dict:
    return {"id": db.new_id("b"), "type": btype, "level": level, "markup": markup}


def doc_hash(blocks: list[dict]) -> str:
    canon = json.dumps([[b["id"], b["type"], b.get("level", 0), b["markup"]] for b in blocks], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf8")).hexdigest()


def text_hash(s: str) -> str:
    return hashlib.sha256(s.encode("utf8")).hexdigest()


def sentences(text: str):
    """Yield (start, end, sentence) with offsets into `text`. Splits on . ! ? and the Hindi danda."""
    out, start = [], 0
    for m in re.finditer(r"(?<![Rr]s\.)(?<=[.!?\u0964])\s+(?=\S)", text):
        out.append((start, m.start(), text[start:m.start()]))
        start = m.end()
    if start < len(text):
        out.append((start, len(text), text[start:]))
    return [(a, b, s) for a, b, s in out if s.strip()]


# ---------------------------------------------------------------- DOCX
def import_docx(data: bytes, *, fresh_ids=True):
    import docx
    d = docx.Document(io.BytesIO(data))
    blocks, warnings = [], []
    for p in d.paragraphs:
        style = (p.style.name if p.style is not None else "Normal") or "Normal"
        runs = []
        for item in p.iter_inner_content():                  # hyperlinks hold their own runs
            runs += getattr(item, "runs", [item])
        style_of = lambda r, k: getattr(r, k) if getattr(r, k) is not None else getattr(r.style.font, k)   # "Strong" and "Emphasis"
        markup = runs_to_markup([(r.text, style_of(r, "bold"), style_of(r, "italic")) for r in runs])
        if not markup.strip():
            continue
        if style == "Title":
            btype, level = "title", 0
        elif style.startswith("Heading"):
            m = re.search(r"(\d+)", style)
            btype, level = "heading", int(m.group(1)) if m else 1
        elif style.startswith("List Bullet"):
            btype, level = "bullet", 0
        elif style.startswith("List Number"):
            btype, level = "number", 0
        else:
            btype, level = _list_type(d, p) or "paragraph", 0
        blocks.append(new_block(btype, markup, level))
    if any(p._p.pPr is not None and p._p.pPr.numPr is not None and p._p.pPr.numPr.ilvl is not None and p._p.pPr.numPr.ilvl.val > 0 for p in d.paragraphs):
        warnings.append("Indented (nested) list levels are shown as one level.")
    if _lost_text(d, blocks):
        warnings.append("Some text in the Word file could not be imported (for example text boxes, content controls or tracked changes). Compare with the original.")
    if d.tables:
        warnings.append("Tables in the Word file were not imported (not supported).")
    if d.inline_shapes:
        warnings.append("Images in the Word file were not imported (not supported).")
    return blocks, warnings


def _list_type(d, p):
    """'bullet' or 'number' when Word's own list numbering is applied to the paragraph (any style name)."""
    from docx.oxml.ns import qn
    try:
        num = p._p.pPr.numPr if p._p.pPr is not None else None
        if num is None and p.style is not None and p.style.element.pPr is not None:
            num = p.style.element.pPr.numPr
        if num is None or num.numId is None or num.numId.val == 0:
            return None
        level = str(num.ilvl.val if num.ilvl is not None else 0)
        root = d.part.numbering_part.element
        abstract = root.num_having_numId(num.numId.val).abstractNumId.val
        for a in root.findall(qn("w:abstractNum")):
            if a.get(qn("w:abstractNumId")) == str(abstract):
                for lvl in a.findall(qn("w:lvl")):
                    if lvl.get(qn("w:ilvl")) == level:
                        fmt = lvl.find(qn("w:numFmt"))
                        return "bullet" if fmt is not None and fmt.get(qn("w:val")) == "bullet" else "number"
        return "number"
    except Exception:
        return None


def _lost_text(d, blocks) -> bool:
    """Compare all body text (outside tables, which have their own warning) with what was imported."""
    from docx.oxml.ns import qn
    everything = [t for t in d.element.body.iter(qn("w:t"))]
    in_table = set(t for tbl in d.element.body.iter(qn("w:tbl")) for t in tbl.iter(qn("w:t")))
    whole = "".join(t.text or "" for t in everything if t not in in_table)
    got = "".join(plain(b["markup"]) for b in blocks)
    squash = lambda s: re.sub(r"\s+", "", s)
    return squash(whole) != squash(got)


def export_docx(blocks: list[dict]) -> bytes:
    import docx
    from docx.oxml.ns import qn
    d = docx.Document()
    numbering = d.part.numbering_part.element
    abstract = numbering.num_having_numId(d.styles["List Number"].element.pPr.numPr.numId.val).abstractNumId.val
    current = None                                  # the running numbered list; a heading ends it
    for b in blocks:
        t, lvl = b["type"], b.get("level", 0) or 1
        if t == "title":
            p = d.add_paragraph(style="Title")
        elif t == "heading":
            p = d.add_paragraph(style=f"Heading {min(max(lvl, 1), 9)}")
        elif t == "bullet":
            p = d.add_paragraph(style="List Bullet")
        elif t == "number":
            p = d.add_paragraph(style="List Number")
            if current is None:
                num = numbering.add_num(abstract)
                num.add_lvlOverride(ilvl=0).add_startOverride(1)
                current = num.numId
            numpr = p._p.get_or_add_pPr().get_or_add_numPr()
            numpr.get_or_add_numId().val = current
            numpr.get_or_add_ilvl().val = 0
        else:
            p = d.add_paragraph()
        if t in ("title", "heading"):
            current = None
        for text, bold, ital in markup_to_runs(b["markup"]):
            # Word cannot hold control characters: a pasted manual line break becomes a line break, the rest are dropped
            text = re.sub(r"[\x00-\x08\x0e-\x1f]", "", text.replace("\x0b", "\n").replace("\x0c", "\n"))
            r = p.add_run(text)
            r.bold = bold or None
            r.italic = ital or None
            rpr = r._r.get_or_add_rPr()
            fonts = rpr.find(qn("w:rFonts"))
            if fonts is None:
                fonts = rpr.makeelement(qn("w:rFonts"), {})
                rpr.insert(0, fonts)
            fonts.set(qn("w:cs"), "Nirmala UI")  # complex-script font so Devanagari renders; text itself is Unicode
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- PDF
def _margin_lines(page) -> set:
    """Text in the top or bottom page margin (running headers, footers, page numbers), one entry per line."""
    height, found = float(page.mediabox.height), {}

    def see(text, cm, tm, font, size):
        y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
        if text.strip() and (y < 42 or y > height - 42):
            found.setdefault(round(y), []).append(text)
    page.extract_text(visitor_text=see)
    squash = lambda t: re.sub(r"\s+", "", t)
    return {squash("".join(parts)) for parts in found.values()} | {squash(t) for parts in found.values() for t in parts}


def extract_pdf(data: bytes):
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(data))
    lines = []
    for pg in r.pages:
        skip = _margin_lines(pg)
        lines += [ln.strip() for ln in (pg.extract_text() or "").splitlines() if re.sub(r"\s+", "", ln) not in skip]
    blocks, buf = [], []

    def flush():
        if buf:
            blocks.append(new_block("paragraph", esc(" ".join(buf))))
            buf.clear()
    for ln in lines:
        if not ln:
            flush(); continue
        is_head = len(ln.split()) <= 6 and not ln.endswith((".", ",", ";", ":")) and not buf
        if is_head:
            flush()
            blocks.append(new_block("heading", esc(ln), 2))
        else:
            buf.append(ln)
            if ln.endswith("."):
                flush()
    flush()
    for i, b in enumerate(blocks):  # source blocks get stable positional ids
        b["id"] = f"sb{i}"
    if blocks and blocks[0]["type"] == "heading":
        blocks[0]["type"] = "title"
    return blocks, []


def to_source_blocks(blocks):
    for i, b in enumerate(blocks):
        b["id"] = f"sb{i}"
    return blocks


def locate(text: str, start, end, quote):
    """Where the selected words are NOW. Offsets can drift when someone types earlier in the paragraph,
    so trust them only if they still spell the selected words; otherwise accept one unique occurrence."""
    valid = isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(text)
    if quote is None:
        return (start, end) if valid else None
    if valid and text[start:end] == quote:
        return start, end
    if quote and text.count(quote) == 1:
        i = text.index(quote)
        return i, i + len(quote)
    return None
