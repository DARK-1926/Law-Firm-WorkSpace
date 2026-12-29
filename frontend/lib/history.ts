// Timed history: a person's typing counts as ONE entry until they stop for `pause` seconds.
// Only the list is grouped. Every saved version is still on the server and can be opened from the entry.
export type Version = {
  id: string; seq: number; branch_id: string; branch?: string; author: string; author_id?: string; note: string; kind: string; parents: string[]; created_at: number;
};
export type Entry = {
  key: string;          // id of the OLDEST save, so an opened entry stays open while the person keeps typing
  items: Version[];     // newest first
  from: number; to: number;
  before?: string;      // the version just before this entry started (what "Show changes" compares with)
  mixed: boolean;       // someone else saved in the middle, so the comparison shows their words too
};

// Resolving a conflict is also saved as an "edit", but it is a decision, not typing.
export const isTyping = (v: Version) => v.kind === "edit" && !v.note.startsWith("Resolved conflict");

export function groupHistory(newestFirst: Version[], pause: number): Entry[] {
  const out: Entry[] = [];
  const at = new Map<Entry, number>();   // where the entry's newest save is in the server's list (numbers restart on each branch)
  let open: Record<string, Entry> = {};
  for (let i = newestFirst.length - 1; i >= 0; i--) {
    const v = newestFirst[i];
    const who = `${v.branch_id}|${v.author_id || v.author}`;   // two people may share a name
    const entry = isTyping(v) ? open[who] : undefined;
    if (entry && v.created_at - entry.to <= pause) {
      if (v.parents[0] !== entry.items[0].id) entry.mixed = true;
      entry.items.unshift(v);
      entry.to = v.created_at;
      at.set(entry, i);
    } else {
      const e: Entry = { key: v.id, items: [v], from: v.created_at, to: v.created_at, before: v.parents[0], mixed: false };
      out.push(e);
      at.set(e, i);
      if (isTyping(v)) open[who] = e;
      else open = {};           // a named version, restore, merge or AI change ends everyone's entry
    }
  }
  return out.sort((a, b) => at.get(a)! - at.get(b)!);
}
