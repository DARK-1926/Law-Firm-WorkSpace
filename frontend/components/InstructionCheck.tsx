"use client";

const STATUS: Record<string, [string, string]> = {          // [words, chip colour]
  differs: ["Differs", "bad"], unclear: ["Unclear, read it", "unk"], not_found: ["Not found in this draft", "unk"],
  matches: ["Matches", "ok"], not_checked: ["Not checked automatically", ""],
};
const WORD: Record<string, [string, string]> = {            // [one, several]
  differs: ["differs", "differ"], unclear: ["unclear", "unclear"], not_found: ["not found", "not found"],
  matches: ["matches", "match"], not_checked: ["not checked", "not checked"],
};
const KIND: Record<string, string> = { liability_cap: "Liability cap", notice_period: "Notice period", effective_date: "Effective date" };

// What the client asked for, beside what the draft says. It warns a lawyer; it never blocks or decides.
export default function InstructionCheck({ items, goToBlock, showOpen, onAsk }: { items: any[]; goToBlock?: (id: string) => void; showOpen?: boolean; onAsk?: (blockId: string) => void }) {
  if (!items?.length) return null;
  const count = (s: string) => items.filter((x) => x.status === s).length;
  const order = Object.keys(STATUS);                        // what needs a look comes first
  const summary = order.filter((s) => count(s)).map((s) => `${count(s)} ${WORD[s][count(s) === 1 ? 0 : 1]}`).join(", ");
  return (
    <details className={"box instr" + (count("differs") ? " instrDiffers" : "")} open={showOpen && count("differs") > 0}>
      <summary><b>Client instructions:</b> {summary}</summary>
      <p className="small">Only liability caps, notice periods and effective dates are compared. Read the rest yourself.</p>
      {[...items].sort((a, b) => order.indexOf(a.status) - order.indexOf(b.status)).map((x, i) => (
        <div key={i} className="change">
          <span className={"chip " + STATUS[x.status][1]}>{STATUS[x.status][0]}</span> {x.kind ? <b>{KIND[x.kind]}</b> : null}
          <div>{x.instruction} <span className="small">({x.source})</span></div>
          {x.asked && (
            <div className="small">Asked: <b>{x.asked}</b>
              {x.found.length > 0 && <> · Draft says: {x.found.map((f: any, j: number) => goToBlock
                ? <button key={j} className="chip" title="Show this paragraph" onClick={() => goToBlock(f.block_id)}>{f.value}</button>
                : <span key={j} className="chip">{f.value}</span>)}</>}
            </div>)}
          {x.updated_by_client && <div className="small warnText">Changed by the client's answer. The instruction above said {x.updated_by_client.was}.</div>}
          {onAsk && x.status === "differs" && x.found[0] && <button className="ghost small" onClick={() => onAsk(x.found[0].block_id)}>Ask the client about this</button>}
        </div>
      ))}
    </details>
  );
}
