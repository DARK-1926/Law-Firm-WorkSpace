// Timed history: one entry per burst of typing, split by a pause.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const path = require("path");
const ts = require("typescript");

const src = fs.readFileSync(path.join(__dirname, "..", "lib/history.ts"), "utf8");
const js = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const m = { exports: {} };
new Function("module", "exports", js)(m, m.exports);
const { groupHistory } = m.exports;

// saves given oldest first as [author, time, kind, note]; returned newest first, like the server
function saves(...list) {
  return list.map(([author, at, kind = "edit", note = "Edited 1 paragraph(s)"], i) => ({
    id: "r" + (i + 1), seq: i + 1, branch_id: "br", author, note, kind, parents: i ? ["r" + i] : [], created_at: at,
  })).reverse();
}
const shape = (groups) => groups.map((g) => `${g.items[0].author}:${g.items.length}`).join(" ");

test("typing without a long pause is one entry", () => {
  const g = groupHistory(saves(["Maya", 0], ["Maya", 3], ["Maya", 20], ["Maya", 45]), 30);
  assert.strictEqual(shape(g), "Maya:4");
  assert.strictEqual(g[0].from, 0);
  assert.strictEqual(g[0].to, 45);
  assert.strictEqual(g[0].mixed, false);
});

test("a pause longer than the chosen time starts a new entry, compared from where it began", () => {
  const g = groupHistory(saves(["Maya", 0], ["Maya", 5], ["Maya", 100], ["Maya", 102]), 30);
  assert.strictEqual(shape(g), "Maya:2 Maya:2");
  assert.strictEqual(g[0].before, "r2");
  assert.strictEqual(shape(groupHistory(saves(["Maya", 0], ["Maya", 5], ["Maya", 100]), 120)), "Maya:3");
});

test("two people typing at once get one entry each, not one per save", () => {
  const g = groupHistory(saves(["Maya", 0], ["Arjun", 1], ["Maya", 2], ["Arjun", 3], ["Maya", 4]), 30);
  assert.strictEqual(shape(g), "Maya:3 Arjun:2");
  assert.ok(g.every((e) => e.mixed));
});

test("named versions, restores and resolved conflicts stay on their own", () => {
  const g = groupHistory(saves(["Maya", 0], ["Maya", 1, "version", "Cap agreed"], ["Maya", 2], ["Maya", 3, "edit", "Resolved conflict (current)"], ["Maya", 4]), 30);
  assert.strictEqual(shape(g), "Maya:1 Maya:1 Maya:1 Maya:1 Maya:1");
});

test("an entry keeps the same key while the person goes on typing", () => {
  const first = groupHistory(saves(["Maya", 0], ["Maya", 2]), 30)[0].key;
  assert.strictEqual(groupHistory(saves(["Maya", 0], ["Maya", 2], ["Maya", 4]), 30)[0].key, first);
});

test("on a new branch, its own work stays above what it inherited from main", () => {
  const v = (id, seq, branch_id, at, parent) => ({ id, seq, branch_id, author: "Maya", note: "Edited 1 paragraph(s)", kind: "edit", parents: parent ? [parent] : [], created_at: at });
  const list = [v("b2", 2, "new", 1002, "b1"), v("b1", 1, "new", 1000, "m7"), v("m7", 7, "main", 5, "m6"), v("m6", 6, "main", 3)];
  const g = groupHistory(list, 30);
  assert.deepStrictEqual(g.map((e) => e.items[0].id), ["b2", "m7"]);
});

test("two people with the same name keep separate entries", () => {
  const list = saves(["Priya Sharma", 100], ["Priya Sharma", 101]);
  list[0].author_id = "u2"; list[1].author_id = "u1";          // newest first
  assert.strictEqual(groupHistory(list, 60).length, 2);
});
