// Inline markup helpers: stored text is plain characters with & < > escaped, plus <b> and <i> tags.
export const esc = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
export const unesc = (s: string) => s.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&");
export const plain = (m: string) => unesc(m.replace(/<\/?[bi]>/g, ""));

// What the user sees in the edit box: real characters plus literal <b>/<i> tags. (A literal "<b>" typed as text is read as bold.)
export const toEdit = (m: string) => unesc(m.replace(/<(\/?[bi])>/g, "<$1>"));

// Only COMPLETE, properly nested tag pairs become formatting. A half-deleted or crossed tag stays as ordinary
// characters, so the result is always something the server accepts and no typed character is ever lost.
export function fromEdit(t: string): string {
  const tag = /<(\/?)([bi])>/g;
  const open: { name: string; at: number }[] = [];
  const real = new Set<number>();
  let m: RegExpExecArray | null;
  while ((m = tag.exec(t))) {
    if (!m[1]) open.push({ name: m[2], at: m.index });
    else if (open.length && open[open.length - 1].name === m[2]) { real.add(open.pop()!.at); real.add(m.index); }
  }
  let out = "", last = 0;
  tag.lastIndex = 0;
  while ((m = tag.exec(t))) {
    if (!real.has(m.index)) continue;
    out += esc(t.slice(last, m.index)) + m[0];
    last = m.index + m[0].length;
  }
  return out + esc(t.slice(last));
}

// True when some <b>/<i> text is shown as ordinary characters because its partner is missing.
export const hasBrokenTag = (markup: string) => /&lt;\/?[bi]&gt;|&lt;\/[bi](?![a-z])|&lt;[bi](?![a-z])|(^|[^&])\/[bi]&gt;/.test(markup);

// The edit box shows <b>/<i> tags, the formatted paragraph does not, so the same letter sits at a different position
// in each. These convert between the two. A real tag takes room only in the edit box; a broken (typed) tag is text.
const TOKEN = /<\/?[bi]>|&(?:amp|lt|gt);|[\s\S]/g;   // a real tag, one escaped character, or one character
const isTag = (t: string) => t.length > 1 && t[0] === "<";

// Position in the edit box -> position in the plain text (used for comment and AI selections).
export function plainOffset(markup: string, editPos: number): number {
  let edit = 0, text = 0;
  for (const t of markup.match(TOKEN) || []) {
    if (edit >= editPos) break;
    if (isTag(t)) edit += t.length;
    else { edit++; text++; }
  }
  return text;
}

// Position in the plain text -> position in the edit box. A selection START goes just before its first letter;
// an END (or a cursor) goes just after the letter before it, so both stay inside the surrounding tags.
export function editOffset(markup: string, textPos: number, side: "start" | "end"): number {
  let edit = 0, text = 0;
  for (const t of markup.match(TOKEN) || []) {
    if (text === textPos && (side === "end" || !isTag(t))) break;
    if (isTag(t)) edit += t.length;
    else { edit++; text++; }
  }
  return edit;
}

// Where the cursor should be after someone else changed the text of the box being edited.
export function moveCaret(before: string, after: string, pos: number): number {
  let head = 0;
  while (head < before.length && head < after.length && before[head] === after[head]) head++;
  let tail = 0;
  while (tail < before.length - head && tail < after.length - head && before[before.length - 1 - tail] === after[after.length - 1 - tail]) tail++;
  if (pos <= head) return pos;                                           // the change is after the cursor
  if (pos >= before.length - tail) return pos + after.length - before.length;   // the change is before it
  return after.length - tail;                                            // the cursor was inside the replaced part
}

// Press B or I on a selection (positions in the edit box). Works on the letters, not on the typed tags, so any
// selection gives properly nested tags: the style is added to the selected letters and every other letter keeps its own.
export function applyStyle(markup: string, editStart: number, editEnd: number, tag: "b" | "i"): string {
  const from = plainOffset(markup, editStart), to = plainOffset(markup, editEnd);
  const letters: { ch: string; b: boolean; i: boolean }[] = [];
  const on = { b: false, i: false };
  for (const t of markup.match(TOKEN) || []) {
    if (isTag(t) && t[0] === "<") on[t.replace(/[<\/>]/g, "") as "b" | "i"] = t[1] !== "/";
    else letters.push({ ch: t, b: on.b, i: on.i });
  }
  letters.slice(from, to).forEach((l) => (l[tag] = true));
  let out = "", bold = false, ital = false;
  for (const l of letters) {
    if (ital && (!l.i || l.b !== bold)) { out += "</i>"; ital = false; }
    if (bold && !l.b) { out += "</b>"; bold = false; }
    if (!bold && l.b) { out += "<b>"; bold = true; }
    if (!ital && l.i) { out += "<i>"; ital = true; }
    out += l.ch;
  }
  return out + (ital ? "</i>" : "") + (bold ? "</b>" : "");
}
