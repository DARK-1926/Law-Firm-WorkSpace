import sqlite3
from pathlib import Path

from app.main import _ACTIVITY_NAMES


def test_every_activity_name_lookup_matches_the_schema():
    conn = sqlite3.connect(":memory:")
    conn.executescript((Path(__file__).parents[1] / "app" / "schema.sql").read_text(encoding="utf-8"))
    for query in _ACTIVITY_NAMES.values():
        conn.execute(query, ("missing",))
