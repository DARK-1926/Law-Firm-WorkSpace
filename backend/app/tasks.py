"""Tasks of one case: who does what, and by when.

A title is case text: it is stored encrypted with the case's key and never written to the audit log.
Partners and editors manage all tasks. An invited reviewer (an outside person) sees only the tasks given
to them and can only tick those off, so the firm's internal to-do list does not leak."""
import datetime

from . import authz, clock, crypto, db
from .authz import AccessRevoked, Forbidden, NotFound

MAX_TITLE = 200


def _manages(role: str) -> bool:
    return "manage_tasks" in authz.ROLE_ACTIONS.get(role, set())


def _date(value):
    return datetime.date.fromisoformat(value).isoformat() if value else None


def _check_assignee(conn, case_id, assignee_id):
    try:
        authz.authorize(conn, assignee_id, "read", case_id)
    except (NotFound, Forbidden, AccessRevoked):
        raise ValueError("That person does not have access to this case.")


def _seen_by(conn, user_id, task_id):
    """The task and the caller's grant, or 'not found' when this caller may not see it."""
    g = authz.authorize_resource(conn, user_id, "read", "task", task_id)
    t = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not _manages(g.role) and t["assignee_id"] != user_id:
        raise NotFound()
    return g, t


def create(conn, user_id, case_id, title, assignee_id, due_date=None, branch_id=None) -> str:
    with db.tx(conn):
        authz.authorize(conn, user_id, "manage_tasks", case_id)
        title = (title or "").strip()
        if not title or len(title) > MAX_TITLE:
            raise ValueError(f"Give the task a title of up to {MAX_TITLE} characters.")
        _check_assignee(conn, case_id, assignee_id)
        if branch_id and authz.resolve_case(conn, "branch", branch_id) != case_id:
            raise NotFound()
        task_id = db.new_id("tsk")
        conn.execute("INSERT INTO tasks(id,case_id,title_enc,assignee_id,due_date,branch_id,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",
                     (task_id, case_id, crypto.seal(conn, case_id, title.encode("utf8")), assignee_id, _date(due_date),
                      branch_id or None, user_id, clock.now()))
        db.audit(conn, user_id, case_id, "task.create", "task", task_id)
    return task_id


def update(conn, user_id, task_id, done=None, assignee_id=None, due_date=None) -> None:
    with db.tx(conn):
        g, t = _seen_by(conn, user_id, task_id)
        if (assignee_id is not None or due_date is not None) and not _manages(g.role):
            raise Forbidden()
        if assignee_id is not None:
            _check_assignee(conn, g.case_id, assignee_id)
            conn.execute("UPDATE tasks SET assignee_id=? WHERE id=?", (assignee_id, task_id))
        if due_date is not None:                                  # an empty text removes the date
            conn.execute("UPDATE tasks SET due_date=? WHERE id=?", (_date(due_date), task_id))
        if assignee_id is not None or due_date is not None:
            db.audit(conn, user_id, g.case_id, "task.update", "task", task_id)
        if done is not None and done != (t["done_at"] is not None):
            conn.execute("UPDATE tasks SET done_at=?, done_by=? WHERE id=?",
                         (clock.now() if done else None, user_id if done else None, task_id))
            db.audit(conn, user_id, g.case_id, "task.done" if done else "task.reopen", "task", task_id)


def delete(conn, user_id, task_id) -> None:
    with db.tx(conn):
        g = authz.authorize_resource(conn, user_id, "manage_tasks", "task", task_id)
        conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        db.audit(conn, user_id, g.case_id, "task.delete", "task", task_id)


def listing(conn, user_id, case_id) -> list[dict]:
    g = authz.authorize(conn, user_id, "read", case_id)
    rows = conn.execute(
        "SELECT t.*, u.name assignee, b.name branch, d.title document, m.revoked_at gone FROM tasks t "
        "JOIN users u ON u.id=t.assignee_id LEFT JOIN branches b ON b.id=t.branch_id "
        "LEFT JOIN documents d ON d.id=b.document_id "
        "LEFT JOIN memberships m ON m.user_id=t.assignee_id AND m.case_id=t.case_id "
        "WHERE t.case_id=? ORDER BY t.due_date IS NULL, t.due_date, t.created_at", (case_id,)).fetchall()
    return [{"id": r["id"], "title": crypto.unseal(conn, case_id, r["title_enc"]).decode("utf8"),
             "assignee_id": r["assignee_id"], "assignee": r["assignee"], "assignee_active": r["gone"] is None,
             "due_date": r["due_date"], "branch_id": r["branch_id"], "branch": r["branch"], "document": r["document"],
             "done": r["done_at"] is not None}
            for r in rows if _manages(g.role) or r["assignee_id"] == user_id]
