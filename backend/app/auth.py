"""Login, session tokens, password hashing (stdlib scrypt)."""
import hashlib
import hmac
import os
import secrets

from . import clock, config


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(pw.encode("utf8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$" + salt.hex() + "$" + h.hex()


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode("utf8"), salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(calc.hex(), h)
    except Exception:
        return False


def _th(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class LoginFailed(Exception):
    pass


class TooMany(Exception):
    pass


def login(conn, username: str, password: str) -> tuple[str, dict]:
    t = clock.now()
    recent = conn.execute("SELECT COUNT(*) c FROM login_attempts WHERE username=? AND ts>?", (username.lower(), t - 300)).fetchone()["c"]
    if recent >= 8:
        raise TooMany()
    u = conn.execute("SELECT * FROM users WHERE username=? AND active=1", (username.lower(),)).fetchone()
    ok = verify_password(password, u["password_hash"]) if u else (verify_password(password, "scrypt$00$00") and False)
    if not ok:
        conn.execute("INSERT INTO login_attempts(username,ts) VALUES(?,?)", (username.lower(), t))
        raise LoginFailed()
    token = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO sessions(token_hash,user_id,expires_at) VALUES(?,?,?)",
                 (_th(token), u["id"], t + config.SESSION_TTL_HOURS * 3600))
    return token, {"id": u["id"], "name": u["name"], "username": u["username"], "firm_id": u["firm_id"]}


def user_from_token(conn, token: str | None):
    """Identity only. Permissions are NOT in the token - they are read from memberships on every call."""
    if not token:
        return None
    row = conn.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.revoked_at IS NULL AND s.expires_at>? AND u.active=1",
        (_th(token), clock.now())).fetchone()
    return row


def logout(conn, token: str) -> None:
    conn.execute("UPDATE sessions SET revoked_at=? WHERE token_hash=?", (clock.now(), _th(token)))
