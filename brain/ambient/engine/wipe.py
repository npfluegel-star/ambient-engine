"""Panic wipe — erase all captured data immediately.

Empties the data tables through the live connection (no file-deletion races with
the running brain), secure-wipes the spool, and resets the ingest cursor.
Settings (config.json) and the spool key are kept unless the caller removes them.
"""

from __future__ import annotations

import sqlite3

from ambient import spoolcrypto
from ambient.config import Paths, paths

_DATA_TABLES = [
    "events", "events_fts", "enrichments", "catches",
    "entities", "entity_aliases", "mcp_audit",
]


def wipe_data(conn: sqlite3.Connection, p: Paths | None = None) -> dict:
    p = p or paths()
    cleared = []
    for table in _DATA_TABLES:
        try:
            conn.execute(f"DELETE FROM {table}")
            cleared.append(table)
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute("DELETE FROM vec_events")
    except sqlite3.OperationalError:
        pass

    spool_files = 0
    for f in sorted(p.spool_dir.glob("*.ndjson")):
        spoolcrypto.secure_delete(f)
        spool_files += 1

    p.offset_path.unlink(missing_ok=True)
    try:
        conn.execute("VACUUM")
    except sqlite3.OperationalError:
        pass
    return {"tables_cleared": cleared, "spool_files_wiped": spool_files}
