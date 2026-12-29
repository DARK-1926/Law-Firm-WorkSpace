// The two pure steps of shared editing, kept apart from React so they can be tested:
//   makeOp      = what I changed compared with the server text my screen is based on
//   applyServer = bring in a newer server copy without losing or undoing anything I have not sent yet
export type Block = { id: string; type: string; level: number; markup: string; src?: string };
export type SyncState = {
  local: Block[]; base: Record<string, string>; baseType: Record<string, string>; baseOrder: string[]; inflight: any | null;
};

// a paragraph's style; heading LEVEL counts, or a level change would be shown as saved without being sent
export const st = (b: { type: string; level?: number }) => `${b.type}|${b.level || 0}`;

function longestCommon(a: string[], b: string[]): Set<string> {
  const n = a.length, m = b.length;
  const len = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) len[i][j] = a[i] === b[j] ? len[i + 1][j + 1] + 1 : Math.max(len[i + 1][j], len[i][j + 1]);
  const out = new Set<string>();
  for (let i = 0, j = 0; i < n && j < m; ) {
    if (a[i] === b[j]) { out.add(a[i]); i++; j++; }
    else if (len[i + 1][j] >= len[i][j + 1]) i++;
    else j++;
  }
  return out;
}

export function makeOp(c: SyncState, isHeld: (id: string) => boolean, all = false): any | null {
  const changes: any[] = [], retypes: any[] = [], inserts: any[] = [], deletes: any[] = [], moves: any[] = [];
  const localIds = new Set(c.local.map((b) => b.id));
  c.local.forEach((b, i) => {
    if (!all && isHeld(b.id)) return;
    if (c.base[b.id] === undefined) {
      let j = i - 1;                                     // previous paragraph the server has (or is about to get)
      while (j >= 0 && !all && c.base[c.local[j].id] === undefined && isHeld(c.local[j].id)) j--;
      inserts.push({ block: { id: b.id, type: b.type, level: b.level, markup: b.markup }, after_id: j >= 0 ? c.local[j].id : null, at_start: j < 0 });
    } else {
      if (b.markup !== c.base[b.id]) changes.push({ block_id: b.id, base: c.base[b.id], new: b.markup });
      if (c.baseType[b.id] !== undefined && st(b) !== c.baseType[b.id]) retypes.push({ block_id: b.id, type: b.type, level: b.level || 0 });
    }
  });
  Object.keys(c.base).forEach((id) => { if (!localIds.has(id) && (all || !isHeld(id))) deletes.push({ block_id: id, base: c.base[id] }); });
  const common = c.local.filter((b) => c.base[b.id] !== undefined).map((b) => b.id);
  const baseCommon = c.baseOrder.filter((id) => localIds.has(id) && c.base[id] !== undefined);
  const stayed = longestCommon(common, baseCommon);          // the largest set still in the same order did not move
  common.forEach((id, i) => {
    if (!stayed.has(id) && (all || !isHeld(id))) moves.push({ block_id: id, after_id: i > 0 ? common[i - 1] : null, at_start: i === 0 });
  });
  if (!changes.length && !retypes.length && !inserts.length && !deletes.length && !moves.length) return null;
  return { changes, retypes, inserts, deletes, moves };
}

export function applyServer(c: SyncState, sb: Block[]): void {
  const sMap: Record<string, Block> = {}; sb.forEach((b) => (sMap[b.id] = b));
  const take = (b: Block) => { c.base[b.id] = b.markup; c.baseType[b.id] = st(b); };
  // A save that is still waiting for its reply may already be on the server (the reply was lost). Where the server
  // shows exactly what was sent, that is now the starting text, so later typing or undoing is measured against it.
  (c.inflight?.inserts || []).forEach((x: any) => {
    if (sMap[x.block.id] && c.base[x.block.id] === undefined) { c.base[x.block.id] = x.block.markup; c.baseType[x.block.id] = st(x.block); }
  });
  (c.inflight?.changes || []).forEach((x: any) => { if (sMap[x.block_id]?.markup === x.new && c.base[x.block_id] !== undefined) c.base[x.block_id] = x.new; });
  (c.inflight?.retypes || []).forEach((x: any) => { if (sMap[x.block_id] && st(sMap[x.block_id]) === st(x)) c.baseType[x.block_id] = st(x); });
  const lb = c.local.filter((b) => c.base[b.id] !== undefined).map((b) => b.id);
  const reordered = lb.join() !== c.baseOrder.filter((id) => lb.includes(id)).join();
  const kept: Block[] = [];
  c.local.forEach((mineB) => {
    const sv = sMap[mineB.id];
    if (!sv) {
      if (c.base[mineB.id] === undefined) kept.push(mineB);                                            // my own unsent new block
      else if (mineB.markup === c.base[mineB.id]) { delete c.base[mineB.id]; delete c.baseType[mineB.id]; }   // removed remotely, untouched by me
      else kept.push(mineB);                                                                           // I edited it: the server will raise a conflict
    } else {
      // text and style are tracked separately: an unsent style change must not keep someone else's old text on screen
      const fresh = c.base[mineB.id] === undefined;
      const sameText = fresh || mineB.markup === c.base[mineB.id], sameStyle = fresh || st(mineB) === c.baseType[mineB.id];
      kept.push({ ...mineB, markup: sameText ? sv.markup : mineB.markup, type: sameStyle ? sv.type : mineB.type, level: sameStyle ? sv.level : mineB.level });
      if (sameText) c.base[sv.id] = sv.markup;             // otherwise base stays the OLD server text, so the server can merge
      if (sameStyle) c.baseType[sv.id] = st(sv);
    }
  });
  const onScreen = new Set(c.local.map((b) => b.id));
  // Paragraphs I deleted but the server has not been told about yet. They must STAY deleted here.
  const iDeleted = new Set(Object.keys(c.base).filter((id) => !onScreen.has(id)));
  iDeleted.forEach((id) => { if (!sMap[id]) { delete c.base[id]; delete c.baseType[id]; } });   // gone on both sides
  (c.inflight?.inserts || []).forEach((x: any) => {        // added, sent, then deleted before the reply came
    const sv = sMap[x.block.id];
    if (sv && !onScreen.has(sv.id)) { take(sv); iDeleted.add(sv.id); }
  });
  const keptIds = new Set(kept.map((b) => b.id));
  let order: Block[];
  if (!reordered) {
    // follow the server order; my unsent new blocks stay after their predecessor
    order = sb.filter((b) => keptIds.has(b.id)).map((b) => kept.find((k) => k.id === b.id) as Block);
    kept.filter((b) => c.base[b.id] === undefined).forEach((m) => {
      const li = c.local.findIndex((b) => b.id === m.id);
      let at = -1;                                          // after the nearest paragraph above it that still exists
      for (let up = li - 1; up >= 0 && at < 0; up--) at = order.findIndex((b) => b.id === c.local[up].id);
      order.splice(at + 1, 0, m);
    });
    c.baseOrder = sb.map((b) => b.id);
  } else order = [...kept];
  sb.forEach((b, idx) => {                                  // blocks that are new to me
    if (iDeleted.has(b.id) || order.some((x) => x.id === b.id)) return;
    const pred = idx > 0 ? sb[idx - 1].id : null;
    const at = pred ? order.findIndex((x) => x.id === pred) : -1;
    order.splice(at + 1, 0, { ...b });
    take(b);
  });
  c.local = order;
}

// Drag and drop: the list with paragraph `id` put just before or after `targetId`; null when nothing would change.
export function placeBlock(list: Block[], id: string, targetId: string, after: boolean): Block[] | null {
  const moving = list.find((b) => b.id === id);
  if (!moving || id === targetId) return null;
  const rest = list.filter((b) => b.id !== id);
  const at = rest.findIndex((b) => b.id === targetId);
  if (at < 0) return null;
  rest.splice(after ? at + 1 : at, 0, moving);
  return rest.some((b, i) => b !== list[i]) ? rest : null;
}
