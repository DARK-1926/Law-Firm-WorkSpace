"""THE authorization function. Every REST route, search, preview, download, WebSocket message and AI
apply step calls authorize()/authorize_resource(). Nothing else reads roles or memberships.
It reads the database fresh on every call - no cached permissions - so revocation is immediate."""
from dataclasses import dataclass

from . import clock

ROLE_ACTIONS = {
    "partner": {"read", "comment", "edit", "branch", "request_review", "approve", "merge", "upload",
                "resolve_conflict", "ai_use", "manage_context", "request_changes", "manage_members", "invite", "manage_tasks", "see_internal", "ask_client"},
    "editor": {"read", "comment", "edit", "branch", "request_review", "merge", "upload",
               "resolve_conflict", "ai_use", "manage_context", "manage_tasks", "see_internal", "ask_client"},
    "invited_reviewer": {"read", "comment", "request_changes"},
}


class NotFound(Exception):
    """Same outward answer for 'does not exist' and 'not yours' so ids/filenames never leak."""


class Forbidden(Exception):
    """Member of the case but role not allowed for this action."""


class AccessRevoked(Exception):
    """The user WAS a member of this case and has been removed (explicit signal for the client)."""


@dataclass
class Grant:
    user_id: str
    user_name: str
    firm_id: str
    case_id: str
    role: str
    permission_version: int


def authorize(conn, user_id: str, action: str, case_id: str) -> Grant:
    user = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if user is None or not user["active"]:
        raise NotFound()
    case = conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    if case is None:
        raise NotFound()
    m = conn.execute("SELECT * FROM memberships WHERE user_id=? AND case_id=?", (user_id, case_id)).fetchone()
    if m is None:
        raise NotFound()
    if m["revoked_at"] is not None:
        raise AccessRevoked()
    # firm check: same firm, or an explicitly invited outside reviewer of that one case
    if case["firm_id"] != user["firm_id"] and m["role"] != "invited_reviewer":
        raise NotFound()
    if action not in ROLE_ACTIONS.get(m["role"], set()):
        raise Forbidden()
    return Grant(user_id, user["name"], user["firm_id"], case_id, m["role"], m["permission_version"])


_RESOLVERS = {
    "case": "SELECT id AS case_id FROM cases WHERE id=?",
    "document": "SELECT case_id FROM documents WHERE id=?",
    "branch": "SELECT d.case_id FROM branches b JOIN documents d ON d.id=b.document_id WHERE b.id=?",
    "revision": "SELECT d.case_id FROM revisions r JOIN documents d ON d.id=r.document_id WHERE r.id=?",
    "file": "SELECT case_id FROM files WHERE id=?",
    "file_version": "SELECT f.case_id FROM file_versions v JOIN files f ON f.id=v.file_id WHERE v.id=?",
    "folder": "SELECT case_id FROM folders WHERE id=?",
    "review": "SELECT case_id FROM review_requests WHERE id=?",
    "comment": "SELECT case_id FROM comments WHERE id=?",
    "ai_request": "SELECT case_id FROM ai_requests WHERE id=?",
    "context": "SELECT case_id FROM case_context WHERE id=?",
    "task": "SELECT case_id FROM tasks WHERE id=?",
    "conflict": "SELECT d.case_id FROM edit_conflicts c JOIN documents d ON d.id=c.document_id WHERE c.id=?",
    "invitation": "SELECT case_id FROM invitations WHERE id=?",
    "finding_correction": "SELECT case_id FROM finding_corrections WHERE id=?",
}


def resolve_case(conn, kind: str, rid: str) -> str:
    row = conn.execute(_RESOLVERS[kind], (rid,)).fetchone()
    if row is None:
        raise NotFound()
    return row["case_id"]


def authorize_resource(conn, user_id: str, action: str, kind: str, rid: str) -> Grant:
    """Map a resource id to its case first, then run the single check for that case."""
    return authorize(conn, user_id, action, resolve_case(conn, kind, rid))


def allowed_case_ids(conn, user_id: str) -> list[str]:
    """Cases the user may read right now (used to scope SQL for list/search)."""
    out = []
    for r in conn.execute("SELECT case_id FROM memberships WHERE user_id=? AND revoked_at IS NULL", (user_id,)):
        try:
            authorize(conn, user_id, "read", r["case_id"])
            out.append(r["case_id"])
        except (NotFound, Forbidden, AccessRevoked):
            pass
    return out


def require_partner_now(conn, user_id: str, case_id: str) -> Grant:
    g = authorize(conn, user_id, "approve", case_id)
    if g.role != "partner":
        raise Forbidden()
    return g


def may(conn, user_id: str, action: str, case_id: str) -> bool:
    try:
        authorize(conn, user_id, action, case_id)
        return True
    except (NotFound, Forbidden, AccessRevoked):
        return False


def partners(conn, case_id: str) -> list[str]:
    """The partners of a case right now."""
    return [r["user_id"] for r in conn.execute(
        "SELECT user_id FROM memberships WHERE case_id=? AND role='partner' AND revoked_at IS NULL ORDER BY id", (case_id,))]


# A client is not a member. Holding this gives no action on the case: only answering the questions sent to them.
def is_client(conn, user_id: str) -> bool:
    return conn.execute("SELECT 1 FROM client_access WHERE user_id=?", (user_id,)).fetchone() is not None


def clients(conn, case_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT u.id, u.name FROM client_access c JOIN users u ON u.id=c.user_id "
        "WHERE c.case_id=? AND c.revoked_at IS NULL AND u.active=1 ORDER BY u.name", (case_id,))]


def client_has(conn, user_id: str, case_id: str) -> bool:
    return any(c["id"] == user_id for c in clients(conn, case_id))
