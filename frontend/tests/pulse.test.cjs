// Words and ordering for Matter Pulse (lib/pulse.ts). Written before the code.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const path = require("path");
const ts = require("typescript");

const root = path.join(__dirname, "..");
function load(file) {
  const src = fs.readFileSync(path.join(root, file), "utf8");
  const js = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
  const m = { exports: {} };
  new Function("module", "exports", "require", js)(m, m.exports, () => { throw new Error("lib/pulse.ts must not import anything"); });
  return m.exports;
}
const pulse = () => load("lib/pulse.ts");

const row = (id, next = []) => ({ block_id: id, next, wording: "The cap is INR 40 lakh.", client: {}, partner: {} });
const step = (who_id, action, who = "Arjun Rao") => ({ who_id, who, action });

test("rows that need someone come first; the rest are the settled ones", () => {
  const { open, settled } = pulse().splitRows([row("a"), row("b", [step("u1", "reply")]), row("c")], "u1");
  assert.deepStrictEqual(open.map((r) => r.block_id), ["b"]);
  assert.deepStrictEqual(settled.map((r) => r.block_id), ["a", "c"]);
});

test("rows waiting for me come before rows waiting for others, keeping their order otherwise", () => {
  const rows = [row("other", [step("u2", "reply")]), row("mine", [step("u1", "approve")]), row("team", [step(null, "fix_or_ask")])];
  assert.deepStrictEqual(pulse().splitRows(rows, "u1").open.map((r) => r.block_id), ["mine", "other", "team"]);
});

test("each action is a plain sentence, and says You for me", () => {
  const { who } = pulse();
  assert.strictEqual(who(step("u1", "approve", "Maya Sen"), "u1"), "You: approve this wording");
  assert.strictEqual(who(step("u9", "answer", "Priya Nair"), "u1"), "Priya Nair: answer the question");
  assert.strictEqual(who(step(null, "fix_or_ask", "Legal team"), "u1"), "Legal team: fix the draft or ask the client");
});

test("no state is ever called just Agreed", () => {
  const { CLIENT, PARTNER } = pulse();
  for (const k of ["not_asked", "waiting", "confirmed", "declined", "clarify", "not_in_official", "reopened"]) assert.ok(CLIENT[k], k);
  for (const k of ["not_approved", "approved", "reopened"]) assert.ok(PARTNER[k], k);
  for (const [words] of [...Object.values(CLIENT), ...Object.values(PARTNER)]) assert.ok(!/agreed/i.test(words), words);
});

test("a task title is short and only offered for firm members, never for the client", () => {
  const { taskFor } = pulse();
  const long = "The liability of the Seller shall not exceed INR 40,00,000 in aggregate for every claim of any kind whatsoever, without exception, and including all costs and interest that may arise. ".repeat(3);
  const t = taskFor({ ...row("a"), wording: long }, step("u1", "ask_again"), ["u1"]);
  assert.strictEqual(t.assignee_id, "u1");
  assert.ok(t.title.startsWith("Ask the client again: "), t.title);
  assert.ok(t.title.length <= 200, String(t.title.length));
  assert.strictEqual(taskFor(row("a"), step("client1", "answer"), ["u1"]), null);
  assert.strictEqual(taskFor(row("a"), step(null, "fix_or_ask"), ["u1"]), null);
});

test("a clause removed from the official copy still has a readable task title", () => {
  const t = pulse().taskFor({ ...row("a"), wording: null }, step("u1", "ask_again"), ["u1"]);
  assert.strictEqual(t.title, "Ask the client again: a removed clause");
});
