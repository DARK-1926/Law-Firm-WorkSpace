"use client";
import { useEffect, useState } from "react";
import { api } from "../lib/api";

// Ask the client about the words on screen. The server refuses if the saved paragraph has moved on meanwhile.
export default function AskClient({ caseId, branchId, blockId, wording, saving, onSent }: { caseId: string; branchId: string; blockId: string; wording: string; saving?: boolean; onSent: () => void }) {
  const [clients, setClients] = useState<any[]>([]);
  const [to, setTo] = useState("");
  const [question, setQuestion] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => { api(`/api/cases/${caseId}/clients`).then(setClients).catch(() => setClients([])); }, [caseId]);
  const client = clients.find((c) => c.id === to) || clients[0];
  if (!client) return <p className="small">No client has been added to this case.</p>;
  const send = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true); setErr(""); setMsg("");
    try {
      await api(`/api/branches/${branchId}/blocks/${blockId}/questions`, { body: { question, wording, client_id: client.id } });
      setQuestion(""); setMsg(`Sent to ${client.name}. Their answer will show in Matter Pulse.`); onSent();
    } catch (x: any) { setErr(x.message); }
    setBusy(false);
  };
  return (
    <form onSubmit={send}>
      {clients.length > 1
        ? <select aria-label="Client" value={client.id} onChange={(e) => setTo(e.target.value)}>{clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select>
        : <p className="small">To {client.name}. They see your question and this paragraph only.</p>}
      <textarea rows={2} maxLength={500} aria-label="Question for the client" placeholder="For example: do you accept this limit?" value={question} onChange={(e) => setQuestion(e.target.value)} />
      <button disabled={busy || saving || !question.trim()}>{saving ? "Saving your text…" : "Send to client"}</button>
      {msg && <span className="small" role="status"> {msg}</span>}
      {err && <div className="banner danger" role="alert">{err}</div>}
    </form>
  );
}
