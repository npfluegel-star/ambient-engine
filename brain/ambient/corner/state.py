"""The Corner — reach-engine persistence + mute.

Self-contained SQLite (its own file, not the encrypted event store): reach-state is
non-sensitive coaching metadata (technique names + counters), so keeping it separate keeps
the hook path light and the module trivially testable with a tmp path.

Tables:
- technique(name PK, state, exposures, reaches, good_streak, updated_at)
- fire(session_id, technique, outcome, delivered, ts)   — audit + mirror
- processed(session_id PK, ts)                           — idempotency (Stop can refire)
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS technique (
    name        TEXT PRIMARY KEY,
    state       TEXT NOT NULL DEFAULT 'unseen',
    exposures   INTEGER NOT NULL DEFAULT 0,
    reaches     INTEGER NOT NULL DEFAULT 0,
    good_streak INTEGER NOT NULL DEFAULT 0,
    updated_at  TEXT
);
CREATE TABLE IF NOT EXISTS fire (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    technique  TEXT NOT NULL,
    outcome    TEXT NOT NULL,
    delivered  TEXT NOT NULL,
    ts         TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS processed (
    session_id TEXT PRIMARY KEY,
    ts         TEXT NOT NULL
);
"""

VALID_STATES = ("unseen", "exposed", "reaching", "internalized")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_db_path() -> Path:
    """The Corner's state file under Ambient's data dir. Falls back gracefully if the
    ambient config isn't importable (e.g. a bare test env)."""
    try:
        from ambient.config import paths
        return paths().data_dir / "corner.sqlite"
    except Exception:
        return Path.home() / "Library" / "Application Support" / "Ambient" / "corner.sqlite"


class CornerState:
    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path) if db_path else default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)

    # --- technique state ---
    def get(self, name: str) -> dict:
        row = self.conn.execute("SELECT * FROM technique WHERE name=?", (name,)).fetchone()
        if row:
            return dict(row)
        return {"name": name, "state": "unseen", "exposures": 0, "reaches": 0,
                "good_streak": 0, "updated_at": None}

    def put(self, name: str, *, state: str, exposures: int, reaches: int,
            good_streak: int) -> None:
        self.conn.execute(
            "INSERT INTO technique(name,state,exposures,reaches,good_streak,updated_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
            "state=excluded.state, exposures=excluded.exposures, reaches=excluded.reaches, "
            "good_streak=excluded.good_streak, updated_at=excluded.updated_at",
            (name, state, exposures, reaches, good_streak, _now()))
        self.conn.commit()

    # --- fire log + idempotency ---
    def log_fire(self, session_id: str, technique: str, outcome: str, delivered: str) -> None:
        self.conn.execute(
            "INSERT INTO fire(session_id,technique,outcome,delivered,ts) VALUES(?,?,?,?,?)",
            (session_id, technique, outcome, delivered, _now()))
        self.conn.commit()

    def live_fired(self, session_id: str, technique: str) -> bool:
        """Did a LIVE nudge already fire for this technique this session? (rate-limit +
        de-dup with the session-end debrief)."""
        return self.conn.execute(
            "SELECT 1 FROM fire WHERE session_id=? AND technique=? AND delivered LIKE 'live-%' "
            "LIMIT 1", (session_id, technique)).fetchone() is not None

    def is_processed(self, session_id: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM processed WHERE session_id=?", (session_id,)).fetchone() is not None

    def mark_processed(self, session_id: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO processed(session_id,ts) VALUES(?,?)",
            (session_id, _now()))
        self.conn.commit()

    def mirror(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM technique ORDER BY name").fetchall()]

    def close(self) -> None:
        self.conn.close()


# --- mute (one-keystroke kill + per-technique) ---------------------------------

def _mute_path() -> Path:
    return default_db_path().with_name("corner-mute.json")


def load_mute() -> dict:
    try:
        return json.loads(_mute_path().read_text())
    except Exception:
        return {"global": False, "techniques": []}


def save_mute(mute: dict) -> None:
    p = _mute_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(mute))


def is_muted(name: str, mute: dict | None = None) -> bool:
    mute = mute if mute is not None else load_mute()
    return bool(mute.get("global")) or name in (mute.get("techniques") or [])
