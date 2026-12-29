// One plain sentence per audit entry. {n} is the name of the thing, {r} the new role.
const SAY: Record<string, string> = {
  "file.upload": "uploaded {n}", "file.new_version": "uploaded a new version of {n}", "file.rename": "renamed a file to {n}",
  "file.move": "moved {n}", "file.read": "opened {n}", "folder.create": "created the folder {n}", "folder.rename": "renamed a folder to {n}",
  "folder.move": "moved the folder {n}", "document.import": "made {n} editable", "document.edit": "edited {n}", "document.export": "exported a Word copy",
  "branch.create": "started the draft {n}", "comment.add": "added a comment", "conflict.resolve": "resolved a conflict",
  "revision.restore": "restored an earlier version of {n}", "review.create": "opened the review {n}", "review.submit": "sent {n} for review",
  "review.approve": "approved {n}", "review.merge": "applied {n}", "merge.preview": "checked the changes in {n}",
  "merge.rejected_stale_approval": "could not merge {n}: the approval was out of date", "review.merge_refused": "tried to merge {n}, which was refused", "approval.superseded": "cancelled the approval on {n} because the text changed",
  "member.remove": "removed {n} from the case", "member.role_change": "changed the role of {n} to {r}", "invite.create": "invited someone as {r}", "invite.cancel": "cancelled an invitation", "file.archive": "archived {n}", "file.restore": "brought {n} back from the archive",
  "document.version": "saved a named version of {n}", "file.review_source": "changed whether the values of {n} are checked",
  "invite.accept": "joined the case as {r}", "context.add": "added a client instruction", "context.update": "changed a client instruction",
  "context.delete": "removed a client instruction", "ai.request": "asked AI for a rewrite", "ai.reply": "received an AI reply",
  "ai.reply_blocked": "had an AI reply blocked", "ai.accept": "accepted an AI rewrite", "ai.reject": "rejected an AI rewrite",
  "ai.cancel": "cancelled an AI request", "ai.retry": "retried an AI request", "ai.undo": "undid an AI rewrite",
  "ai.feedback": "gave feedback on an AI rewrite", "ai.stale_rejected": "had a late AI reply thrown away",
  "ai.service_policy": "changed the AI service setting", "finding.correction": "corrected a checked value",
  "finding.confirm": "confirmed a correction",
  "client.ask": "asked the client about {n}", "client.answer": "answered a question about {n}", "client.remove": "removed the client {n}",
  "clause.approve": "approved a paragraph of {n}",
  "task.create": "added a task", "task.update": "changed a task", "task.done": "finished a task",
  "task.reopen": "reopened a task", "task.delete": "removed a task",
};

export function sentence(a: { action: string; name?: string | null; detail: string }): string {
  let role = "";
  try { role = (JSON.parse(a.detail).role || "").replace("_", " "); } catch { /* no role */ }
  const text = SAY[a.action] || a.action.replace(/[._]/g, " ");
  return text.replace("{n}", a.name || "an item").replace("{r}", role || "a member");
}

// the same person doing the same thing again and again becomes one line with a count
export function grouped<T extends { actor: string; action: string; name?: string | null; detail: string }>(list: T[]) {
  const out: { text: string; times: number; first: T; all: T[] }[] = [];
  for (const a of list) {
    const text = sentence(a), last = out[out.length - 1];
    if (last && last.first.actor === a.actor && last.text === text) { last.times++; last.all.push(a); }
    else out.push({ text, times: 1, first: a, all: [a] });
  }
  return out;
}
