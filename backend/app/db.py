"""SQLite access. WAL + synchronous=FULL + foreign keys. Writes use BEGIN IMMEDIATE so a multi-table
change (merge, edit + idempotency row + revision) is all-or-nothing."""
import contextlib
import json
import sqlite3
import uuid
from pathlib import Path

from . import clock, config


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.db_path(), timeout=15, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript((Path(__file__).parent / "schema.sql").read_text(encoding="utf8"))
    upgrade(conn)


def upgrade(conn: sqlite3.Connection) -> None:
    """Add what newer versions need to a database that already holds work. Safe to run every time."""
    conn.executescript((Path(__file__).parent / "upgrade.sql").read_text(encoding="utf8"))
    if not any(col[1] == "parent_id" for col in conn.execute("PRAGMA table_info(comments)")):
        conn.execute("ALTER TABLE comments ADD COLUMN parent_id TEXT REFERENCES comments(id)")      # set on replies
    # Firm-only comments. What was written before the flag existed: an outside reviewer's words stay visible to
    # them, everything a firm member wrote becomes firm-only. Decided once, when the column is added.
    # Someone whose role was ever changed may have written as a firm member, so theirs stays in the firm.
    for table, case in (("comments", "comments.case_id"),
                        ("review_comments", "(SELECT case_id FROM review_requests r WHERE r.id=review_comments.review_id)")):
        if any(col[1] == "internal" for col in conn.execute(f"PRAGMA table_info({table})")):
            continue
        with tx(conn):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN internal INTEGER NOT NULL DEFAULT 1")
            conn.execute(f"UPDATE {table} SET internal=0 WHERE EXISTS (SELECT 1 FROM memberships m "
                         f"WHERE m.user_id={table}.author_id AND m.role='invited_reviewer' AND m.case_id={case}) "
                         f"AND NOT EXISTS (SELECT 1 FROM audit_log a WHERE a.action='member.role_change' AND a.target_id={table}.author_id AND a.case_id={case})")


@contextlib.contextmanager
def tx(conn: sqlite3.Connection):
    """All-or-nothing write transaction."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def audit(conn, actor_id, case_id, action, target_type=None, target_id=None, revision_id=None, **detail) -> None:
    """Audit rows carry ids, hashes and lengths only - never document text (enforced by callers + a test)."""
    conn.execute(
        "INSERT INTO audit_log(ts,actor_id,case_id,action,target_type,target_id,revision_id,detail) VALUES(?,?,?,?,?,?,?,?)",
        (clock.now(), actor_id, case_id, action, target_type, target_id, revision_id, json.dumps(detail, sort_keys=True)),
    )
