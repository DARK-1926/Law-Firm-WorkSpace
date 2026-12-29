"""Team: invitations (single-use, expiring), role change, removal. Changes apply on the very next request
because authorize() reads memberships fresh; callers also push a live notice (hub)."""
import hashlib
import re
import secrets

from . import auth, authz, clock, config, db
from .authz import Forbidden, NotFound, authorize, authorize_resource


class InviteInvalid(Exception):
    pass


def team(conn, user_id, case_id):
    authorize(conn, user_id, "read", case_id)
    return [dict(user_id=r["id"], name=r["name"], username=r["username"], role=r["role"], firm_id=r["firm_id"], active=r["revoked_at"] is None, revoked_at=r["revoked_at"])
            for r in conn.execute("SELECT u.id,u.name,u.username,u.firm_id,m.role,m.revoked_at FROM memberships m JOIN users u ON u.id=m.user_id WHERE m.case_id=? ORDER BY m.revoked_at IS NOT NULL, u.name", (case_id,))]


def create_invitation(conn, user_id, case_id, email, role):
    if role not in ("editor", "invited_reviewer"):
        raise InviteInvalid("Role must be editor or invited_reviewer.")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email.strip()):
        raise InviteInvalid("Enter a full email address.")
    with db.tx(conn):
        authorize(conn, user_id, "invite", case_id)
        token = secrets.token_urlsafe(24)
        iid = db.new_id("inv")
        conn.execute("INSERT INTO invitations(id,case_id,email,role,token_hash,expires_at,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",
                     (iid, case_id, email.strip().lower(), role, hashlib.sha256(token.encode()).hexdigest(),
                      clock.now() + config.INVITE_TTL_HOURS * 3600, user_id, clock.now()))
        db.audit(conn, user_id, case_id, "invite.create", "invitation", iid, None, role=role)
    return iid, token


def accept_invitation(conn, user_id, token):
    """Single use: the UPDATE only succeeds while used_at IS NULL and not expired, so concurrent/second uses fail."""
    th = hashlib.sha256(token.encode()).hexdigest()
    with db.tx(conn):
        u = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        inv = conn.execute("SELECT * FROM invitations WHERE token_hash=?", (th,)).fetchone()
        if not inv or inv["email"] != u["email"].lower() or authz.is_client(conn, user_id):     # a client never joins the team
            raise InviteInvalid("This invitation is not valid.")
        ex = conn.execute("SELECT * FROM memberships WHERE user_id=? AND case_id=?", (user_id, inv["case_id"])).fetchone()
        if ex and ex["revoked_at"] is None:                       # checked before the token is used up
            raise InviteInvalid("You already have access to this case. A partner can change your role on the Team tab.")
        if ex and inv["created_at"] <= ex["revoked_at"]:
            raise InviteInvalid("This invitation was cancelled when your access was removed.")
        firm = conn.execute("SELECT firm_id FROM cases WHERE id=?", (inv["case_id"],)).fetchone()["firm_id"]
        if firm != u["firm_id"] and inv["role"] != "invited_reviewer":
            raise InviteInvalid("Someone outside the firm can only join as an invited reviewer.")
        n = conn.execute("UPDATE invitations SET used_at=? WHERE id=? AND used_at IS NULL AND expires_at>?", (clock.now(), inv["id"], clock.now())).rowcount
        if n != 1:
            raise InviteInvalid("This invitation has expired or was already used.")
        if ex:
            conn.execute("UPDATE memberships SET role=?, revoked_at=NULL, permission_version=permission_version+1, granted_at=? WHERE id=?", (inv["role"], clock.now(), ex["id"]))
        else:
            conn.execute("INSERT INTO memberships(user_id,case_id,role,granted_at) VALUES(?,?,?,?)", (user_id, inv["case_id"], inv["role"], clock.now()))
        db.audit(conn, user_id, inv["case_id"], "invite.accept", "invitation", inv["id"], None, role=inv["role"])
    return inv["case_id"]


def _void_approvals(conn, case_id, user_id):
    """Inside the caller's transaction. The preview stays, so another partner can approve it."""
    for a in conn.execute("SELECT a.id, a.review_id FROM approvals a JOIN review_requests r ON r.id=a.review_id "
                          "WHERE a.approver_id=? AND a.status='valid' AND r.case_id=?", (user_id, case_id)).fetchall():
        conn.execute("UPDATE approvals SET status='superseded', reason='the approving partner is no longer a partner on this case' WHERE id=?", (a["id"],))
        conn.execute("UPDATE review_requests SET state='In Review', updated_at=? WHERE id=? AND state='Approved'", (clock.now(), a["review_id"]))


def change_role(conn, actor_id, case_id, target_user_id, role):
    if role not in ("partner", "editor", "invited_reviewer"):
        raise InviteInvalid("Unknown role.")
    with db.tx(conn):
        authorize(conn, actor_id, "manage_members", case_id)
        m = conn.execute("SELECT * FROM memberships WHERE user_id=? AND case_id=? AND revoked_at IS NULL", (target_user_id, case_id)).fetchone()
        if not m:
            raise NotFound()
        if m["role"] == "partner" and role != "partner" and conn.execute("SELECT COUNT(*) c FROM memberships WHERE case_id=? AND role='partner' AND revoked_at IS NULL", (case_id,)).fetchone()["c"] <= 1:
            raise InviteInvalid("A case must keep at least one partner.")
        outside = conn.execute("SELECT 1 FROM users u, cases c WHERE u.id=? AND c.id=? AND u.firm_id<>c.firm_id", (target_user_id, case_id)).fetchone()
        if outside and role != "invited_reviewer":
            raise InviteInvalid("Someone outside the firm can only be an invited reviewer.")
        conn.execute("UPDATE memberships SET role=?, permission_version=permission_version+1 WHERE id=?", (role, m["id"]))
        if role != "partner":
            _void_approvals(conn, case_id, target_user_id)
        db.audit(conn, actor_id, case_id, "member.role_change", "user", target_user_id, None, role=role)


def remove_member(conn, actor_id, case_id, target_user_id):
    with db.tx(conn):
        authorize(conn, actor_id, "manage_members", case_id)
        m = conn.execute("SELECT * FROM memberships WHERE user_id=? AND case_id=? AND revoked_at IS NULL", (target_user_id, case_id)).fetchone()
        if not m:
            raise NotFound()
        if m["role"] == "partner" and conn.execute("SELECT COUNT(*) c FROM memberships WHERE case_id=? AND role='partner' AND revoked_at IS NULL", (case_id,)).fetchone()["c"] <= 1:
            raise InviteInvalid("A case must keep at least one partner.")
        conn.execute("UPDATE memberships SET revoked_at=?, permission_version=permission_version+1 WHERE id=?", (clock.now(), m["id"]))
        conn.execute("UPDATE invitations SET expires_at=? WHERE case_id=? AND used_at IS NULL AND email=(SELECT lower(email) FROM users WHERE id=?)",
                     (clock.now(), case_id, target_user_id))
        _void_approvals(conn, case_id, target_user_id)
        db.audit(conn, actor_id, case_id, "member.remove", "user", target_user_id)


def pending_invitations(conn, user_id, case_id):
    authorize(conn, user_id, "invite", case_id)
    return [dict(id=i["id"], email=i["email"], role=i["role"], expires_at=i["expires_at"])
            for i in conn.execute("SELECT * FROM invitations WHERE case_id=? AND used_at IS NULL AND expires_at>? ORDER BY created_at", (case_id, clock.now()))]


def cancel_invitation(conn, user_id, invitation_id):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "invite", "invitation", invitation_id)
        conn.execute("UPDATE invitations SET expires_at=? WHERE id=? AND used_at IS NULL", (clock.now(), invitation_id))
        db.audit(conn, user_id, g.case_id, "invite.cancel", "invitation", invitation_id)
