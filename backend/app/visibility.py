"""Firm-only comments: who may see which. An invited reviewer is an outside person and never receives an
internal comment - not its text, its quoted words, its id, or a trace that it happened."""
import json

from .authz import ROLE_ACTIONS


def sees_internal(role: str) -> bool:
    return "see_internal" in ROLE_ACTIONS.get(role, set())


def internal_to_write(role: str, asked) -> bool:
    """Firm members' words are firm-only unless they say otherwise. An outsider's words are always shared."""
    return sees_internal(role) and asked is not False


def comment_flags(conn, case_id) -> dict:
    return {r["id"]: bool(r["internal"]) for r in conn.execute("SELECT id, internal FROM comments WHERE case_id=?", (case_id,))}


def shown(flags: dict, role: str, entries: list) -> list:
    """Open-comment entries (also the copies stored inside old previews) as this role may see them."""
    out = [{**e, "internal": flags.get(e["id"], True)} for e in entries]
    return out if sees_internal(role) else [e for e in out if not e["internal"]]


def shown_ids(flags: dict, role: str, ids: list) -> list:
    return ids if sees_internal(role) else [i for i in ids if not flags.get(i, True)]


# the firm's own administration, AI use and to-do list are not an outsider's business
FIRM_BUSINESS = ("invite.", "member.", "context.", "ai.", "task.", "client.", "clause.", "review.merge_refused")


def activity_row(conn, case_id, role, row, flags):
    """An activity row as this role may see it: the detail text, or None if the row is not for them."""
    detail = row["detail"]
    if sees_internal(role):
        return detail
    if row["action"].startswith(FIRM_BUSINESS):
        return None
    if row["target_type"] == "comment" and flags.get(row["target_id"], True):
        return None
    if row["action"] in ("review.comment", "review.changes"):
        internal = json.loads(detail or "{}").get("internal")
        if internal is None:       # written before the flag existed: shared only if an outsider wrote it
            internal = conn.execute("SELECT 1 FROM memberships m WHERE m.user_id=? AND m.case_id=? AND m.role='invited_reviewer' AND NOT EXISTS "
                                    "(SELECT 1 FROM audit_log a WHERE a.action='member.role_change' AND a.target_id=m.user_id AND a.case_id=m.case_id)",
                                    (row["actor_id"], case_id)).fetchone() is None
        if internal:
            return None
    if row["action"] == "review.merge":
        data = json.loads(detail)
        for c in data.get("resolved_conflicts", []):
            c["open_comments"] = shown_ids(flags, role, c.get("open_comments", []))
        detail = json.dumps(data, sort_keys=True)
    return detail
