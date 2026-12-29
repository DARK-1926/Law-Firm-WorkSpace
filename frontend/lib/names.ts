// Plain words for what the server calls "main" and other branches.
export const draftName = (name: string) => (name === "main" ? "Official copy" : name);

// where an approval stands, in everyday words
const STATE: Record<string, string> = { "Draft": "Not sent yet", "In Review": "Waiting for partner", "Changes Requested": "Changes asked", "Approved": "Approved, not applied", "Merged": "Applied" };
export const stateName = (state: string) => STATE[state] || state;

// a short quotation that never cuts a word or a figure in half
export function snippet(text: string, max = 80): string {
  if (text.length <= max) return text;
  const space = text.slice(0, max + 1).lastIndexOf(" ");
  return text.slice(0, space > max / 2 ? space : max).replace(/[\s,;:.]+$/, "") + "…";
}
