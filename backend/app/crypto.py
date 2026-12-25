"""Envelope encryption: master key (env APP_MASTER_KEY, or auto-created data/master.key for local dev)
wraps one random Fernet data key per case; the data key encrypts that case's files and text."""
import json
import os

from cryptography.fernet import Fernet

from . import config

_MAGIC = b"case:"


def _master() -> Fernet:
    key = os.environ.get("APP_MASTER_KEY")
    if not key:
        p = config.data_dir() / "master.key"
        if not p.exists():
            p.write_bytes(Fernet.generate_key())
        key = p.read_bytes().decode()
    return Fernet(key.encode() if isinstance(key, str) else key)


def _case_fernet(conn, case_id: str) -> Fernet:
    row = conn.execute("SELECT wrapped_key FROM case_keys WHERE case_id=?", (case_id,)).fetchone()
    if row is None:
        dek = Fernet.generate_key()
        wrapped = _master().encrypt(_MAGIC + case_id.encode() + b"|" + dek)
        conn.execute("INSERT OR IGNORE INTO case_keys(case_id,wrapped_key) VALUES(?,?)", (case_id, wrapped))
        row = conn.execute("SELECT wrapped_key FROM case_keys WHERE case_id=?", (case_id,)).fetchone()
    plain = _master().decrypt(bytes(row["wrapped_key"]))
    prefix = _MAGIC + case_id.encode() + b"|"
    if not plain.startswith(prefix):  # wrapped key bound to its case: a swapped row is rejected
        raise ValueError("wrapped key does not belong to this case")
    return Fernet(plain[len(prefix):])


def seal(conn, case_id: str, data: bytes) -> bytes:
    return _case_fernet(conn, case_id).encrypt(data)


def unseal(conn, case_id: str, token: bytes) -> bytes:
    return _case_fernet(conn, case_id).decrypt(bytes(token))


def seal_json(conn, case_id: str, obj) -> bytes:
    return seal(conn, case_id, json.dumps(obj, ensure_ascii=False).encode("utf8"))


def unseal_json(conn, case_id: str, token: bytes):
    return json.loads(unseal(conn, case_id, token).decode("utf8"))
