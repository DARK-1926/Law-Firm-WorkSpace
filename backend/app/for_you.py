""""For you": what in one case is waiting for this person - a mention, an answer to their comment, a review to decide.
Worked out from the stored comments and reviews each time it is read, so it can never fall out of step with them."""
from . import client_questions, visibility as V

TEXT = 120


def listing(conn, user_id, case_id, role) -> list[dict]:
    name = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM users")}
    rows = conn.execute(
        "SELECT c.*, m.user_id IS NOT NULL mentioned FROM comments c "
        "LEFT JOIN comment_mentions m ON m.comment_id=c.id AND m.user_id=:me "
        "LEFT JOIN comments p ON p.id=c.parent_id "
        "WHERE c.case_id=:case AND c.author_id<>:me AND (m.user_id IS NOT NULL OR p.author_id=:me) "
        "AND c.state='open' AND COALESCE(p.state, 'open')='open' "          # a resolved thread needs no one
        "AND NOT EXISTS (SELECT 1 FROM comment_seen s WHERE s.comment_id=c.id AND s.user_id=:me)",
        {"me": user_id, "case": case_id}).fetchall()
    items = [{"kind": "mention" if c["mentioned"] else "reply", "comment_id": c["id"], "review_id": None, "branch_id": c["branch_id"],
              "block_id": c["block_id"], "by": name.get(c["author_id"], "?"), "text": c["body"][:TEXT], "ts": c["created_at"]}
             for c in rows if V.sees_internal(role) or not c["internal"]]
    if role == "partner":
        for r in conn.execute("SELECT * FROM review_requests WHERE case_id=? AND state='In Review'", (case_id,)):
            items.append({"kind": "review", "comment_id": None, "review_id": r["id"], "branch_id": r["source_branch_id"], "block_id": None,
                          "by": name.get(r["created_by"], "?"), "text": r["title"], "ts": r["updated_at"]})
    if V.sees_internal(role):
        items += client_questions.for_user(conn, user_id, case_id)
    return sorted(items, key=lambda i: i["ts"], reverse=True)
