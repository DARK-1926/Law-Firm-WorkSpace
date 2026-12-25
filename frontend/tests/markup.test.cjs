// Run: npm test   (no extra libraries: Node's own test runner + the TypeScript compiler already installed)
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const path = require("path");
const ts = require("typescript");

function load(rel) {
  const src = fs.readFileSync(path.join(__dirname, "..", rel), "utf8");
  const js = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
  const m = { exports: {} };
  new Function("module", "exports", "require", js)(m, m.exports, require);
  return m.exports;
}
const M = load("lib/markup.ts");

// same rule as the server (backend/app/blocks.py: balanced)
function balanced(markup) {
  const stack = [];
  for (const m of markup.match(/<[^>]*>|<|>/g) || []) {
    const t = /^<(\/?)(b|i)>$/.exec(m);
    if (!t) return false;
    if (!t[1]) stack.push(t[2]);
    else if (stack.pop() !== t[2]) return false;
  }
  return stack.length === 0;
}

test("complete tags become formatting", () => {
  assert.strictEqual(M.fromEdit("a <b>bold</b> and <i>it <b>both</b></i>"), "a <b>bold</b> and <i>it <b>both</b></i>");
});

test("whatever is typed, the result is always accepted by the server", () => {
  const cases = ["<b>word</b", "<b>word/b>", "word</b>", "<b>word", "<b><i>x</b></i>", "a<<b>>c", "</i><i>", "<b></b></b>", "x < y & z > 0",
    "<b>one <i>two</b> three</i>"];
  const full = "Hello <b>bold</b> <i>it</i> end";
  for (let i = 0; i < full.length; i++) cases.push(full.slice(0, i) + full.slice(i + 1));
  for (const c of cases) assert.ok(balanced(M.fromEdit(c)), "rejected by server: " + c + " -> " + M.fromEdit(c));
});

test("the user's characters are never changed or lost", () => {
  for (const c of ["<b>word</b", "<b><i>x</b></i>", "x < y & z > 0", "<b>ok</b> <i>broken</i"]) assert.strictEqual(M.toEdit(M.fromEdit(c)), c);
});

test("a broken tag is detected so the editor can warn", () => {
  assert.strictEqual(M.hasBrokenTag(M.fromEdit("<b>word</b")), true);
  assert.strictEqual(M.hasBrokenTag(M.fromEdit("<b>word</b> x < y")), false);
});

test("edit-box positions and plain-text positions agree, also inside bold and italic", () => {
  const markup = "The <b>liability</b> cap &amp; <i>notice</i> period";
  const edit = M.toEdit(markup), text = M.plain(markup);
  for (const word of ["The", "liability", "abil", "cap", "&", "notice", "period"]) {
    const s = text.indexOf(word), e = s + word.length;
    const es = M.editOffset(markup, s, "start"), ee = M.editOffset(markup, e, "end");
    assert.strictEqual(edit.slice(es, ee), word);
    assert.strictEqual(M.plainOffset(markup, es), s);
    assert.strictEqual(M.plainOffset(markup, ee), e);
  }
});

test("a broken tag counts as ordinary text in positions", () => {
  const markup = M.fromEdit("<b>word and more");
  assert.strictEqual(M.plainOffset(markup, 3), 3);
  assert.strictEqual(M.editOffset(markup, 7, "end"), 7);
});

test("the cursor stays by the same words when someone else changes the paragraph", () => {
  const { moveCaret } = M;
  const old = "The fee is payable monthly.";
  assert.strictEqual(moveCaret(old, old + " Added.", 10), 10);          // change after the cursor
  assert.strictEqual(moveCaret(old, "PRE " + old, 10), 14);             // change before the cursor
  assert.strictEqual(moveCaret(old, "The fee is owed monthly.", 14), 15); // cursor inside the replaced word: end of the new word
  assert.strictEqual(moveCaret(old, "", 10), 0);
});

test("B and I never produce crossed or literal tags", () => {
  const bold = "a <b>bold words</b> here";
  const crossed = M.applyStyle(bold, M.editOffset(bold, 7, "start"), M.editOffset(bold, 15, "end"), "i");
  assert.ok(balanced(crossed));
  assert.strictEqual(M.plain(crossed), "a bold words here");
  const inner = M.applyStyle(bold, M.editOffset(bold, 2, "start"), M.editOffset(bold, 6, "end"), "b");
  assert.strictEqual(inner, bold);
  const plainText = M.applyStyle("x &lt; y and z", 0, 5, "b");
  assert.strictEqual(M.plain(plainText), "x < y and z");
  assert.ok(balanced(plainText));
});
