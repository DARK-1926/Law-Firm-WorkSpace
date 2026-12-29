// Small rules for the case home page.

// a date as YYYY-MM-DD on the person's own calendar (toISOString would give the UTC day)
const day = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

export function dueLabel(due: string | null, now = new Date()): { text: string; urgent: boolean } | null {
  if (!due) return null;
  const nice = new Date(due + "T00:00:00").toLocaleDateString("en-GB", { day: "numeric", month: "short" });
  if (due < day(now)) return { text: `Overdue since ${nice}`, urgent: true };
  if (due === day(now)) return { text: "Due today", urgent: true };
  if (due === day(new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1))) return { text: "Due tomorrow", urgent: false };
  return { text: `Due ${nice}`, urgent: false };
}

// the reader's own tasks on top; the server's order (by due date) is kept inside each half
export const mineFirst = <T extends { assignee_id: string }>(tasks: T[], me: string): T[] =>
  [...tasks].sort((a, b) => Number(b.assignee_id === me) - Number(a.assignee_id === me));

// reviews that still need somebody to act, and what they are waiting for
export const NEXT_STEP: Record<string, string> = {
  Draft: "not sent for approval yet",
  "In Review": "waiting for a partner to decide",
  "Changes Requested": "changes were asked for",
  Approved: "approved, not merged yet",
};
