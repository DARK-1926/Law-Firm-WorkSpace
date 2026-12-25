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
