// The two editor hooks, run outside a browser with a tiny stand-in for React, the socket and the window.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const path = require("path");
const ts = require("typescript");

function load(file, deps) {
  const src = fs.readFileSync(path.join(__dirname, "..", "lib", file), "utf8");
  const js = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
  const m = { exports: {} };
  new Function("module", "exports", "require", js)(m, m.exports, (name) => deps[name]);
  return m.exports;
}

// Just enough React: state and refs keep their slot between renders, effects run again when their inputs change.
function fakeReact() {
  const slots = [], pending = [];
  let i = 0;
  const react = {
    useState(init) { const n = i++; if (!(n in slots)) slots[n] = init; return [slots[n], (v) => (slots[n] = typeof v === "function" ? v(slots[n]) : v)]; },
    useRef(init) { const n = i++; if (!(n in slots)) slots[n] = { current: init }; return slots[n]; },
    useCallback(fn) { i++; return fn; },
    useEffect(fn, deps) {
      const n = i++, old = slots[n];
      if (old && deps && old.deps.every((d, k) => d === deps[k])) return;
      pending.push(() => { if (old && old.clean) old.clean(); slots[n] = { deps, clean: fn() }; });
    },
  };
  const render = (hook) => { i = 0; const out = hook(); pending.splice(0).forEach((run) => run()); return out; };
  const unmount = () => slots.forEach((s) => s && s.clean && s.clean());
  return { react, render, unmount };
}

function editor() {
  const sockets = [];
  class Socket {
    constructor() { this.sent = []; sockets.push(this); }
    send(text) { this.sent.push(JSON.parse(text)); }
    close() {}                                  // like a browser, onclose arrives later: the test calls it
    receive(message) { this.onmessage({ data: JSON.stringify(message) }); }
  }
  const stored = {};
  global.WebSocket = Socket;
  global.localStorage = { getItem: (k) => stored[k] ?? null, setItem: (k, v) => (stored[k] = v), removeItem: (k) => delete stored[k] };
  global.window = { addEventListener() {}, removeEventListener() {} };
  let n = 0;
  const { react, render, unmount } = fakeReact();
  const { useSharedDoc } = load("useSharedDoc.ts", {
    react, "./sync": load("sync.ts", {}),
    "./api": { getToken: () => "t", newBlockId: () => "b_new" + ++n, uid: () => "op" + ++n, wsUrl: () => "ws://test" },
  });
  const block = (id) => ({ id, type: "paragraph", level: 0, markup: "text of " + id });
  const snapshot = { type: "snapshot", branch_id: "br", revision_id: "r1", blocks: [block("b_1"), block("b_2")] };
  return { sockets, snapshot, unmount, doc: () => render(() => useSharedDoc("br", "u1")) };
}

const lastOp = (socket) => socket.sent.filter((m) => m.type === "op").pop().op;

test("a second refused paragraph does not hide the first NOT saved warning", () => {
  const e = editor();
  e.doc();
  const ws = e.sockets[0];
  ws.receive(e.snapshot);
  for (const id of ["b_1", "b_2"]) {
    e.doc().edit(id, "changed " + id);
    e.doc().saveNow();
    ws.receive({ type: "op_rejected", op_id: lastOp(ws).op_id, code: "bad_op", block_id: id });
  }
  assert.deepStrictEqual([...e.doc().heldIds].sort(), ["b_1", "b_2"]);
  e.unmount();
});

test("going offline and straight back online is not undone by the old socket closing", async () => {
  const e = editor();
  e.doc();
  e.sockets[0].receive(e.snapshot);
  e.doc().setOffline(true);
  e.doc().setOffline(false);
  e.sockets[1].receive(e.snapshot);
  e.sockets[0].onclose();                      // the old connection finishes closing only now
  assert.strictEqual(e.doc().status, "saved");
  await new Promise((done) => setTimeout(done, 1700));
  assert.strictEqual(e.sockets.length, 2, "no extra reconnect was scheduled");
  e.unmount();
});

test("only the finger that started a drag can move or drop the paragraph", () => {
  const handlers = {};
  global.window = { innerHeight: 1000, scrollBy() {}, addEventListener: (k, f) => (handlers[k] = f), removeEventListener: (k) => delete handlers[k] };
  global.document = { getElementById: (id) => ({ getBoundingClientRect: () => ({ top: { "blk-a": 0, "blk-b": 100 }[id], height: 100, bottom: { "blk-a": 100, "blk-b": 200 }[id] }) }) };
  global.requestAnimationFrame = () => 1;
  global.cancelAnimationFrame = () => {};
  const drops = [];
  const { react, render, unmount } = fakeReact();
  const { useBlockDrag } = load("useBlockDrag.ts", { react });
  const hook = () => render(() => useBlockDrag(["a", "b"], (...args) => drops.push(args)));
  const press = (pointerId, clientY) => ({ button: 0, pointerId, clientY, preventDefault() {} });

  hook().start("a")(press(1, 20));
  hook();                                       // the drag is on, so the listeners are attached
  hook().start("b")(press(2, 120));             // a second finger presses another handle
  assert.strictEqual(hook().drag.id, "a");
  handlers.pointerup({ pointerId: 2, clientY: 150 });
  handlers.pointercancel({ pointerId: 2 });
  assert.ok(hook().drag, "the other finger lifting leaves the drag alone");
  handlers.pointermove({ pointerId: 1, clientY: 180 });
  handlers.pointerup({ pointerId: 1, clientY: 180 });
  assert.deepStrictEqual(drops, [["a", "b", true]]);
  assert.strictEqual(hook().drag, null);
  unmount();
});
