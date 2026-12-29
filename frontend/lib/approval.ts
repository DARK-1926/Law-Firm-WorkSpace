// "Send for partner approval": one press creates the review, submits it and prepares the preview.
type Call = (url: string, opts?: any) => Promise<any>;

export async function sendForApproval(call: Call, o: { sourceBranchId: string; targetBranchId: string; title: string; reviews: any[] }): Promise<string> {
  // a review of the same two drafts that is not merged yet is reused, never duplicated
  const open = (o.reviews || []).find((r) => r.state !== "Merged" && r.source_branch_id === o.sourceBranchId && r.target_branch_id === o.targetBranchId);
  if (open?.state === "Approved") return open.id;          // sending again would throw the approval away
  const id: string = open ? open.id : (await call("/api/reviews", { body: { source_branch_id: o.sourceBranchId, target_branch_id: o.targetBranchId, title: o.title.trim() || "Review" } })).id;
  if (!open || open.state === "Draft" || open.state === "Changes Requested") await call(`/api/reviews/${id}/submit`, { method: "POST" });
  try { await call(`/api/reviews/${id}/preview`, { body: { resolutions: {} } }); } catch { /* it was sent; the review screen says what is left to do */ }
  return id;
}
