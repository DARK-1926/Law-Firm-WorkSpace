// Words and ordering for Matter Pulse. The states themselves are worked out by the server.
export const CLIENT: Record<string, [string, string]> = {          // [words, chip colour]
  not_asked: ["Not asked", ""], waiting: ["Waiting for answer", "unk"], confirmed: ["Confirmed", "ok"],
  declined: ["Said no", "bad"], clarify: ["Wants clarification", "unk"],
  not_in_official: ["Confirmed, not in the official copy yet", "unk"], reopened: ["Reopened", "bad"],
};
export const PARTNER: Record<string, [string, string]> = {
  not_approved: ["Not approved", ""], approved: ["Approved", "ok"], reopened: ["Reopened", "bad"],
};
const DO: Record<string, string> = {
  answer: "answer the question", reply: "reply to the client", ask_again: "ask the client again",
  send_for_review: "send the change for approval", approve: "approve this wording", fix_or_ask: "fix the draft or ask the client",
};
const TASK: Record<string, string> = {
  reply: "Reply to the client", ask_again: "Ask the client again", send_for_review: "Send for approval", approve: "Approve the wording",
};

export type Step = { who_id: string | null; who: string; action: string };

// nobody can ask about, or approve, a paragraph that is no longer there
const GONE: Record<string, string> = { ask_again: "tell the client the paragraph was removed", approve: "check that removing it was intended" };

export const who = (s: Step, me: string, gone = false) => `${s.who_id === me ? "You" : s.who}: ${(gone && GONE[s.action]) || DO[s.action] || s.action}`;

export function splitRows<T extends { next: Step[] }>(rows: T[], me: string): { open: T[]; settled: T[] } {
  const mine = (r: T) => (r.next.some((s) => s.who_id === me) ? 0 : 1);
  return { open: rows.filter((r) => r.next.length).sort((a, b) => mine(a) - mine(b)), settled: rows.filter((r) => !r.next.length) };
}

// A task can only be given to someone in the case team, so none is offered for the client or for "the team".
export function taskFor(row: { wording: string | null }, s: Step, team: string[]): { title: string; assignee_id: string } | null {
  if (!s.who_id || !team.includes(s.who_id) || !TASK[s.action]) return null;
  const text = row.wording ?? "a removed clause";
  const cut = text.length > 80 ? text.slice(0, text.lastIndexOf(" ", 80)) + "…" : text;
  return { title: `${TASK[s.action]}: ${cut}`, assignee_id: s.who_id };
}
