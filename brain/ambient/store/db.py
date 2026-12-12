"""SQLite connection, schema application, and sqlite-vec loading.

v1 relies on FileVault + 0600 perms + Keychain (for secrets) rather than
app-level SQLCipher. The `_apply_pragmas` / connection seam is where a
SQLCipher `PRAGMA key` would be injected as a hardening upgrade later.
"""

from __future__ import annotations

import sqlite3
from importlib import resources
from pathlib import Path

from ambient.config import EMBED_DIM, Paths, paths

_SCHEMA = resources.files("ambient.store").joinpath("schema.sql").read_text()


def _apply_pragmas(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")


def try_load_vec(conn: sqlite3.Connection) -> bool:
    """Load the sqlite-vec extension. Returns True if available.

    Vector search degrades gracefully: if the extension can't load (e.g. a
    Python build without enable_load_extension), the rest of the store still
    works and FTS keyword search remains available.
    """
    try:
        import sqlite_vec  # noqa: PLC0415
    except ImportError:
        return False
    try:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        return True
    except (AttributeError, sqlite3.OperationalError):
        return False


def _ensure_vec_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"CREATE VIRTUAL TABLE IF NOT EXISTS vec_events "
        f"USING vec0(embedding float[{EMBED_DIM}]);"
    )
    # Voice corpus vectors — powers hybrid (bm25 + semantic) recall over the voice table.
    conn.execute(
        f"CREATE VIRTUAL TABLE IF NOT EXISTS vec_voice "
        f"USING vec0(embedding float[{EMBED_DIM}]);"
    )


def connect(p: Paths | None = None) -> sqlite3.Connection:
    """Open a connection, apply pragmas, load vec if present. Does NOT init schema.

    Uses SQLCipher when available + keyed, else plain SQLite (FileVault).
    """
    p = p or paths()
    from ambient.store import crypto

    if crypto.available() and crypto.key_present(p):
        conn = crypto.connect_encrypted(str(p.db_path), p)
        if conn is not None:
            _apply_pragmas(conn)
            try_load_vec(conn)
            crypto._set_active(True)
            return conn
    crypto._set_active(False)

    conn = sqlite3.connect(str(p.db_path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    _apply_pragmas(conn)
    if try_load_vec(conn):
        conn.execute("SELECT 1;")  # touch; table created in init()
    return conn


def init(p: Paths | None = None) -> dict:
    """Create the DB and apply schema idempotently. Returns a small status dict."""
    p = (p or paths())
    p.ensure()
    conn = connect(p)
    try:
        conn.executescript(_SCHEMA)
        _migrate(conn)
        vec_ok = try_load_vec(conn)
        if vec_ok:
            _ensure_vec_table(conn)
        # Lock the DB file down to owner-only.
        try:
            Path(p.db_path).chmod(0o600)
        except OSError:
            pass
        return {
            "db_path": str(p.db_path),
            "vec_enabled": vec_ok,
            "tables": _table_names(conn),
        }
    finally:
        conn.close()


def encryption_enabled() -> bool:
    """Whether the DB is opened via SQLCipher. Implemented in the crypto layer."""
    try:
        from ambient.store import crypto

        return crypto.active()
    except ImportError:
        return False


def _migrate(conn: sqlite3.Connection) -> None:
    """Additive, non-destructive migrations for existing databases."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(events)").fetchall()}
    if "text" not in cols:
        conn.execute("ALTER TABLE events ADD COLUMN text TEXT")
    if "llm_tried" not in cols:
        conn.execute("ALTER TABLE events ADD COLUMN llm_tried INTEGER NOT NULL DEFAULT 0")
    if "session_id" not in cols:
        conn.execute("ALTER TABLE events ADD COLUMN session_id INTEGER")

    scols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
    if scols and "category" not in scols:
        conn.execute("ALTER TABLE sessions ADD COLUMN category TEXT")

    ccols = {r["name"] for r in conn.execute("PRAGMA table_info(catches)").fetchall()}
    if ccols and "feedback" not in ccols:
        conn.execute("ALTER TABLE catches ADD COLUMN feedback TEXT")
    if ccols and "relevance" not in ccols:
        conn.execute("ALTER TABLE catches ADD COLUMN relevance REAL")

    pcols = {r["name"] for r in conn.execute("PRAGMA table_info(code_prompts)").fetchall()}
    for col in ("edits_after", "commands_after", "errors_after", "corrected"):
        if pcols and col not in pcols:
            conn.execute(f"ALTER TABLE code_prompts ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0")

    vcols = {r["name"] for r in conn.execute("PRAGMA table_info(voice)").fetchall()}
    if vcols and "embedded" not in vcols:
        conn.execute("ALTER TABLE voice ADD COLUMN embedded INTEGER NOT NULL DEFAULT 0")

    cscols = {r["name"] for r in conn.execute("PRAGMA table_info(code_sessions)").fetchall()}
    for col in ("agents", "parallel_turns", "max_parallel", "plan_gates"):
        if cscols and col not in cscols:
            conn.execute(f"ALTER TABLE code_sessions ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0")

    jcols = {r["name"] for r in conn.execute("PRAGMA table_info(judgments)").fetchall()}
    if jcols:  # Track A structured-capture columns (legacy mined rows stay provenance='mined')
        for col, ddl in (("rejected", "TEXT"), ("why", "TEXT"), ("certified_at", "TEXT"),
                         ("status", "TEXT NOT NULL DEFAULT 'drafted'")):
            if col not in jcols:
                conn.execute(f"ALTER TABLE judgments ADD COLUMN {col} {ddl}")
        # index created here (not in schema.sql) so it never references `status` pre-migration
        conn.execute("CREATE INDEX IF NOT EXISTS idx_judgments_status ON judgments(status)")

    decols = {r["name"] for r in conn.execute("PRAGMA table_info(drive_episodes)").fetchall()}
    if decols and "flagged" not in decols:   # Stage 2b: did the prior turn fire the redline gate?
        conn.execute("ALTER TABLE drive_episodes ADD COLUMN flagged INTEGER NOT NULL DEFAULT 0")

    fcols = {r["name"] for r in conn.execute("PRAGMA table_info(friction_candidates)").fetchall()}
    if fcols and "score" not in fcols:        # friction-observer: honest rank key (count × automatability)
        conn.execute("ALTER TABLE friction_candidates ADD COLUMN score REAL NOT NULL DEFAULT 0")

    # Backfill the prompt FTS for existing rows (triggers only catch new inserts, so
    # already-parsed sessions wouldn't get indexed otherwise).
    try:
        n_fts = conn.execute("SELECT COUNT(*) c FROM code_prompts_fts").fetchone()["c"]
        n_p = conn.execute("SELECT COUNT(*) c FROM code_prompts").fetchone()["c"]
        if n_fts == 0 and n_p:
            conn.execute("INSERT INTO code_prompts_fts(rowid, text) "
                         "SELECT id, text FROM code_prompts")
    except sqlite3.OperationalError:
        pass  # FTS5 unavailable — search falls back to LIKE

    # Rebuild a legacy contentless FTS into a content-bearing one (enables
    # DELETE/UPDATE for retention + snippet()).
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE name = 'events_fts'"
    ).fetchone()
    if row and "content=" in (row["sql"] or ""):
        from ambient.ingest.normalize import fts_text

        conn.execute("DROP TABLE events_fts")
        conn.execute("CREATE VIRTUAL TABLE events_fts USING fts5(text, tokenize='unicode61')")
        for r in conn.execute(
            "SELECT rowid_alias, app_name, window_title, text FROM events"
        ).fetchall():
            txt = fts_text({"app_name": r["app_name"],
                            "window_title": r["window_title"], "text": r["text"]})
            conn.execute("INSERT INTO events_fts(rowid, text) VALUES (?, ?)",
                         (r["rowid_alias"], txt))


def _table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name;"
    ).fetchall()
    return [r["name"] for r in rows]
