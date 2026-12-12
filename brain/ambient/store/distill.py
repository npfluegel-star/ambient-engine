"""Distillation corpus store — high-quality (task -> output) teacher pairs captured
from the big model (nightly precompute) and interactive Claude (approved /twin-inbox
drafts). The small twin trains on these to get smart at the user's recurring tasks.
Read/write only of the user's own data; deduped on (task, source).
"""

from __future__ import annotations

import sqlite3


def record(conn: sqlite3.Connection, task: str, output: str, source: str) -> int:
    """Log one teacher pair. Returns 1 if inserted, 0 if empty or already present."""
    t, o = (task or "").strip(), (output or "").strip()
    if not t or not o:
        return 0
    cur = conn.execute(
        "INSERT OR IGNORE INTO distill(task, output, source) VALUES (?,?,?)",
        (t[:4000], o[:8000], source))
    return cur.rowcount


def all_pairs(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT task, output, source, created_at FROM distill "
        "ORDER BY created_at DESC").fetchall()
