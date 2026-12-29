// Shared-editing rules: nothing typed, moved or deleted may be undone by another person's save.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const path = require("path");
const ts = require("typescript");

const src = fs.readFileSync(path.join(__dirname, "..", "lib/sync.ts"), "utf8");
const js = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const m = { exports: {} };
new Function("module", "exports", js)(m, m.exports);
const { applyServer, makeOp, placeBlock, st } = m.exports;

const b = (id, markup, type = "paragraph", level = 0) => ({ id, markup, type, level });
const doc = () => [b("a", "one"), b("b", "two"), b("c", "three")];
function open() {
  const s = { local: doc(), base: {}, baseType: {}, baseOrder: ["a", "b", "c"], inflight: null };
  doc().forEach((x) => { s.base[x.id] = x.markup; s.baseType[x.id] = st(x); });
  return s;
}
const none = () => false;
const ids = (s) => s.local.map((x) => x.id).join();

test("a deletion survives another person's save and is still sent", () => {
  const s = open();
  s.local.splice(1, 1);
  applyServer(s, [b("a", "one, edited by them"), b("b", "two"), b("c", "three")]);
  assert.strictEqual(ids(s), "a,c");
  assert.deepStrictEqual(makeOp(s, none).deletes, [{ block_id: "b", base: "two" }]);
});

test("a deletion survives when my own order also changed", () => {
  const s = open();
  s.local = [s.local[2], s.local[0]];
  applyServer(s, doc());
  assert.strictEqual(ids(s), "c,a");
});

test("a deletion of words they changed is sent with the old text, so the server can raise a conflict", () => {
  const s = open();
  s.local.splice(1, 1);
  applyServer(s, [b("a", "one"), b("b", "two changed"), b("c", "three")]);
  assert.strictEqual(makeOp(s, none).deletes[0].base, "two");
});

test("a paragraph added, sent and deleted again stays deleted", () => {
  const s = open();
  s.inflight = { inserts: [{ block: b("n", "new") }] };
  applyServer(s, [...doc(), b("n", "new")]);
  assert.strictEqual(ids(s), "a,b,c");
  assert.strictEqual(makeOp(s, none).deletes[0].block_id, "n");
});

test("their new paragraph appears and deleted-by-both is forgotten", () => {
  const s = open();
  s.local.splice(1, 1);
  applyServer(s, [b("a", "one"), b("c", "three"), b("z", "theirs")]);
  assert.strictEqual(ids(s), "a,c,z");
  assert.strictEqual(makeOp(s, none), null);
});

test("an unsent heading level change is kept while their new text is shown", () => {
  const s = open();
  s.local[0] = b("a", "one", "heading", 3);
  applyServer(s, [b("a", "one more"), b("b", "two"), b("c", "three")]);
  assert.deepStrictEqual([s.local[0].markup, st(s.local[0])], ["one more", "heading|3"]);
  assert.strictEqual(makeOp(s, none).retypes[0].level, 3);
});

test("a new paragraph stays in place when the paragraph above it was deleted by someone else", () => {
  const s = open();
  s.local.splice(2, 0, b("n", "mine"));
  applyServer(s, [b("a", "one"), b("c", "three")]);
  assert.strictEqual(ids(s), "a,n,c");
  assert.strictEqual(makeOp(s, none).inserts[0].after_id, "a");
});

test("lost reply: typing more in a new paragraph is not thrown away", () => {
  const s = open();
  s.local.push(b("n", "Notice: 30 days written notice is required."));
  s.inflight = { inserts: [{ block: b("n", "Notice: 30") }] };
  applyServer(s, [...doc(), b("n", "Notice: 30")]);
  assert.strictEqual(s.local[3].markup, "Notice: 30 days written notice is required.");
  assert.deepStrictEqual(makeOp(s, none).changes, [{ block_id: "n", base: "Notice: 30", new: "Notice: 30 days written notice is required." }]);
});

test("lost reply: undoing an edit afterwards is not reversed", () => {
  const s = open();
  s.inflight = { changes: [{ block_id: "a", base: "one", new: "one two" }] };
  applyServer(s, [b("a", "one two"), b("b", "two"), b("c", "three")]);
  assert.strictEqual(s.local[0].markup, "one");
  assert.deepStrictEqual(makeOp(s, none).changes, [{ block_id: "a", base: "one two", new: "one" }]);
});

test("one move up sends exactly one move", () => {
  const s = open();
  s.local = [s.local[0], s.local[2], s.local[1]];
  assert.strictEqual(makeOp(s, none).moves.length, 1);
});

test("dragging a paragraph to another place sends one move", () => {
  const s = open();
  s.local = placeBlock(s.local, "c", "a", false);
  assert.strictEqual(ids(s), "c,a,b");
  assert.deepStrictEqual(makeOp(s, none).moves, [{ block_id: "c", after_id: null, at_start: true }]);
});

test("dropping a paragraph where it already is changes nothing", () => {
  assert.strictEqual(placeBlock(doc(), "b", "b", true), null);
  assert.strictEqual(placeBlock(doc(), "b", "a", true), null);
  assert.strictEqual(placeBlock(doc(), "b", "c", false), null);
});
