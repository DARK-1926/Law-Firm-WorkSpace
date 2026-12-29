// "Send for approval" (lib/approval.ts) and the message after a first merge preview. Written before the code.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const path = require("path");
const ts = require("typescript");

const root = path.join(__dirname, "..");

function load(file, require_) {
  const src = fs.readFileSync(path.join(root, file), "utf8");
  const js = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  const m = { exports: {} };
  new Function("module", "exports", "require", js)(m, m.exports, require_);
  return m.exports;
}

// lib files may import each other; nothing else is provided
const libRequire = (extra = {}) => function req(name) {
  const key = name.replace(/^(\.\.?\/|@\/)(lib\/)?/, "");
  if (key in extra) return extra[key];
  const helper = `lib/${key}.ts`;                                  // else it is a component the screen draws
  return load(fs.existsSync(path.join(root, helper)) ? helper : `components/${key}.tsx`, req);
};

// ------------------------------------------------------------------ sendForApproval
// Loaded inside each test, so a missing file fails every test on its own.
const helper = () => load("lib/approval.ts", libRequire()).sendForApproval;

// Stands in for api(): same rule for the method, answers slowly, and notes anything started before the last answer.
function server({ fail = null } = {}) {
  const calls = [];
  let busy = 0, overlapped = false;
  const call = async (url, opts = {}) => {
    const method = (opts.method || (opts.body !== undefined ? "POST" : "GET")).toUpperCase();
    calls.push({ method, url, body: opts.body });
    if (busy) overlapped = true;
    busy++;
    await new Promise((done) => setTimeout(done, 5));
    busy--;
    const step = url === "/api/reviews" ? "create" : url.split("/").pop();
    if (fail && fail.step === step) throw fail.error;
    if (step === "create") return { id: "rv_new" };
    return step === "preview" ? { id: "pv1" } : { ok: true };
  };
  return { call, calls, overlapped: () => overlapped, lines: () => calls.map((c) => `${c.method} ${c.url}`) };
}

const review = (id, state, source = "br_src", target = "br_main") => ({ id, state, source_branch_id: source, target_branch_id: target });
const ask = (reviews = [], title = "Cap change") => ({ sourceBranchId: "br_src", targetBranchId: "br_main", title, reviews });
const freshLines = ["POST /api/reviews", "POST /api/reviews/rv_new/submit", "POST /api/reviews/rv_new/preview"];

test("a new request is created, submitted and previewed, one after the other", async () => {
  const s = server();
  assert.strictEqual(await helper()(s.call, ask()), "rv_new");
  assert.deepStrictEqual(s.lines(), freshLines);
  assert.deepStrictEqual(s.calls[0].body, { source_branch_id: "br_src", target_branch_id: "br_main", title: "Cap change" });
  assert.deepStrictEqual(s.calls[2].body, { resolutions: {} });
  assert.strictEqual(s.overlapped(), false, "each step must wait for the one before");
});

for (const [label, title] of [["an empty", ""], ["a blank", "  \t "]]) {
  test(`${label} title becomes "Review"`, async () => {
    const s = server();
    await helper()(s.call, ask([], title));
    assert.strictEqual(s.calls[0].body.title, "Review");
  });
}

for (const state of ["Draft", "Changes Requested"]) {
  test(`an existing ${state} review is reused: submitted and previewed, not duplicated`, async () => {
    const s = server();
    assert.strictEqual(await helper()(s.call, ask([review("rv1", state)])), "rv1");
    assert.deepStrictEqual(s.lines(), ["POST /api/reviews/rv1/submit", "POST /api/reviews/rv1/preview"]);
    assert.deepStrictEqual(s.calls[1].body, { resolutions: {} });
    assert.strictEqual(s.overlapped(), false);
  });
}

test("an existing In Review review is reused without submitting again", async () => {
  const s = server();
  assert.strictEqual(await helper()(s.call, ask([review("rv1", "In Review")])), "rv1");
  assert.deepStrictEqual(s.lines(), ["POST /api/reviews/rv1/preview"]);
});

test("an Approved review is left exactly as it is, so the approval stands", async () => {
  const s = server();
  assert.strictEqual(await helper()(s.call, ask([review("rv1", "Approved")])), "rv1");
  assert.deepStrictEqual(s.lines(), []);
});

test("a Merged review does not count", async () => {
  const s = server();
  assert.strictEqual(await helper()(s.call, ask([review("rv_old", "Merged")])), "rv_new");
  assert.deepStrictEqual(s.lines(), freshLines);
});

test("an open review is found even when a Merged one is listed before it", async () => {
  const s = server();
  assert.strictEqual(await helper()(s.call, ask([review("rv_old", "Merged"), review("rv2", "Draft")])), "rv2");
  assert.ok(!s.lines().includes("POST /api/reviews"));
});

test("a review of other drafts, or of the same two the other way round, is not reused", async () => {
  const s = server();
  const others = [review("a", "Draft", "br_other", "br_main"), review("b", "Draft", "br_src", "br_other"), review("c", "Approved", "br_main", "br_src")];
  assert.strictEqual(await helper()(s.call, ask(others)), "rv_new");
  assert.deepStrictEqual(s.lines(), freshLines);
});

test("a failed create is passed on and nothing else is tried", async () => {
  const error = new Error("cannot create");
  const s = server({ fail: { step: "create", error } });
  const send = helper();
  await assert.rejects(() => send(s.call, ask()), (e) => e === error);
  assert.deepStrictEqual(s.lines(), ["POST /api/reviews"]);
});

for (const existing of [false, true]) {
  test(`a failed submit is passed on (${existing ? "existing" : "new"} review)`, async () => {
    const error = new Error("cannot submit");
    const s = server({ fail: { step: "submit", error } });
    const send = helper();
    await assert.rejects(() => send(s.call, ask(existing ? [review("rv1", "Draft")] : [])), (e) => e === error);
    assert.ok(!s.lines().some((l) => l.endsWith("/preview")));
  });

  test(`a failed preview still gives the review id (${existing ? "existing" : "new"} review)`, async () => {
    const s = server({ fail: { step: "preview", error: new Error("conflicts to resolve") } });
    assert.strictEqual(await helper()(s.call, ask(existing ? [review("rv1", "Draft")] : [])), existing ? "rv1" : "rv_new");
    assert.ok(s.lines().some((l) => l.endsWith("/preview")), "the preview was tried");
  });
}

// ------------------------------------------------------------------ the review screen after a first preview
// Just enough React to draw the screen and press a button. Each component keeps its own slots.
function screen(deps) {
  const instances = new Map(), effects = [];
  let slots, i;
  const slot = (make) => { const n = i++; if (!(n in slots)) slots[n] = make(); return slots[n]; };
  const effect = (fn, on) => {
    const own = slots, n = i++, old = own[n];
    if (old && on && old.on && old.on.every((d, k) => Object.is(d, on[k]))) return;
    own[n] = { on, clean: old && old.clean };
    effects.push(() => { if (own[n].clean) own[n].clean(); own[n].clean = fn(); });
  };
  const useState = (init) => {
    const s = slot(() => ({ v: typeof init === "function" ? init() : init }));
    if (!s.set) s.set = (v) => (s.v = typeof v === "function" ? v(s.v) : v);
    return [s.v, s.set];
  };
  const react = {
    useState, useEffect: effect, useLayoutEffect: effect,
    useRef: (init) => slot(() => ({ current: init })),
    useMemo: (fn) => { i++; return fn(); },
    useCallback: (fn) => { i++; return fn; },
    useReducer: (reduce, init) => { const [v, set] = useState(init); return [v, (a) => set((x) => reduce(x, a))]; },
    useId: () => "id" + i++,
  };
  const jsx = (type, props) => ({ type, props: props || {} });
  const jsxRuntime = { jsx, jsxs: jsx, Fragment: "fragment" };

  const expand = (node, where) => {
    if (node === null || node === undefined || typeof node === "boolean") return [];
    if (Array.isArray(node)) return node.flatMap((n, k) => expand(n, `${where}.${k}`));
    if (typeof node !== "object") return [String(node)];
    if (typeof node.type === "function") {
      const key = `${where}/${node.type.name}`;
      if (!instances.has(key)) instances.set(key, []);
      slots = instances.get(key);
      i = 0;
      return expand(node.type(node.props), key);
    }
    return [{ type: node.type, props: node.props, children: expand(node.props.children, `${where}/${node.type}`) }];
  };

  const extra = { react, "react/jsx-runtime": jsxRuntime, icons: { __esModule: true, default: () => null }, ...deps };
  const require_ = libRequire(extra);
  return { require_, render: (element) => { const tree = expand(element, "root"); effects.splice(0).forEach((run) => run()); return tree; }, jsx,
    unmount: () => instances.forEach((s) => s.forEach((x) => x && x.clean && x.clean())) };
}

const words = (nodes) => nodes.map((n) => (typeof n === "string" ? n : words(n.children))).join("");
const all = (nodes) => nodes.flatMap((n) => (typeof n === "string" ? [] : [n, ...all(n.children)]));
const settle = async () => { for (let k = 0; k < 10; k++) await new Promise((done) => setImmediate(done)); };

for (const state of ["Draft", "In Review"]) {
  test(`preparing the first preview of a never-approved ${state} review does not say earlier approvals are gone`, async () => {
    const preview = { id: "pv1", base_label: "version #1 of main", ours_rev: "rev_ours", theirs_rev: "rev_theirs", merged_hash: "abc", stale: false,
      warnings: [], conflicts: [], resolutions: {}, unresolved: [], open_conflicts: [], changes: [], combined: [], target_changes: [], blocks: [] };
    const data = { id: "rv1", case_id: "c1", title: "Cap change", state, my_role: "editor", created_by: "Arjun",
      source_branch: { id: "br_src", name: "side" }, target_branch: { id: "br_main", name: "main" },
      approvals: [], comments: [], merge: null, decisions: [], preview_withdrawn: false, preview: null };
    const posted = [];
    const api = async (url, opts = {}) => {
      if (url === "/api/reviews/rv1/preview") { posted.push(opts.body); data.preview = preview; return preview; }
      return structuredClone(data);
    };
    const realApi = load("lib/api.ts", libRequire());
    const ui = screen({ api: { ...realApi, api, download: async () => {} } });
    const timers = { set: global.setInterval, clear: global.clearInterval };
    global.setInterval = () => 0;                       // the screen's 4 second refresh is not wanted here
    global.clearInterval = () => {};
    try {
      const Screen = load("components/ReviewScreen.tsx", ui.require_).default;
      const draw = () => ui.render(ui.jsx(Screen, { reviewId: "rv1", me: { id: "u1" }, go() {} }));
      draw();
      await settle();
      const button = all(draw()).find((n) => n.type === "button" && /merge preview/i.test(words(n.children)));
      assert.ok(button, "the screen offers to prepare a merge preview");
      await button.props.onClick();
      await settle();
      const shown = words(draw());
      assert.strictEqual(posted.length, 1, "the preview was requested");
      assert.match(shown, /What merging changes/, "the preview is on screen");
      assert.doesNotMatch(shown, /approvals?\b[^.]*no longer|no longer[^.]*\bapprovals?/i);
    } finally {
      ui.unmount();
      global.setInterval = timers.set;
      global.clearInterval = timers.clear;
    }
  });
}
