// Case home: how due dates are worded and whose tasks come first.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const path = require("path");
const ts = require("typescript");

const src = fs.readFileSync(path.join(__dirname, "..", "lib/tasks.ts"), "utf8");
const js = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const m = { exports: {} };
new Function("module", "exports", js)(m, m.exports);
const { dueLabel, mineFirst } = m.exports;

const early = new Date(2027, 0, 31, 0, 30);   // just after midnight, at the end of a month

test("a due date is read on the local calendar", () => {
  assert.deepStrictEqual(dueLabel("2027-01-31", early), { text: "Due today", urgent: true });
  assert.deepStrictEqual(dueLabel("2027-02-01", early), { text: "Due tomorrow", urgent: false });
  assert.deepStrictEqual(dueLabel("2027-01-30", early), { text: "Overdue since 30 Jan", urgent: true });
  assert.deepStrictEqual(dueLabel("2027-02-10", early), { text: "Due 10 Feb", urgent: false });
  assert.strictEqual(dueLabel(null, early), null);
});

test("my tasks come first and the order inside each group is kept", () => {
  const list = [["a", "x"], ["b", "me"], ["c", "x"], ["d", "me"]].map(([id, assignee_id]) => ({ id, assignee_id }));
  assert.strictEqual(mineFirst(list, "me").map((t) => t.id).join(""), "bdac");
  assert.strictEqual(list.map((t) => t.id).join(""), "abcd");
});
