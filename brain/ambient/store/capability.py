"""Unified versioned capability archive (Deeper Dream, Pillar 5) — the substrate Stage 6 self-rewrite needs.

Today the system's capabilities live scattered: tools + agents + skills as files, negative-knowledge in dead_ends,
undos in saga, oracles in sealed_oracle. Before the system may safely rewrite its OWN capabilities (Stage 6), it
needs ONE searchable, provenance-tagged, VERSIONED catalog of what those capabilities are — so every promotion can
emit a replayable evidence bundle and a later replay against the current archive is a drift/silent-regression alarm.

Each entry carries the SIX provenance axes (the metadata that lets a self-modifying loop reason about safety):
  authority      — who may invoke it        (human | orchestrator | auto)
  scope          — blast radius             (local | repo | external)
  mutability     — does it change state      (read_only | mutating)
  provenance     — where it came from        (human | generated | imported)
  recoverability — how rollback-able it is    (reversible | compensable | irreversible)  [see engine.reversibility]
  actionability  — does it act or inform     (informational | actionable)

Versioned + append-only: registering a changed capability adds a NEW version row (old ones are kept as lineage);
an unchanged re-register is idempotent (no new row). Model-free. Composes store.deadends (negative-knowledge is a
first-class capability kind so the catalog is genuinely unified).
"""

from __future__ import annotations

import hashlib
import sqlite3

KINDS = ("tool", "agent", "skill", "dead_end")
AXES = ("authority", "scope", "mutability", "provenance", "recoverability", "actionability")
_ALLOWED = {
    "authority": {"human", "orchestrator", "auto"},
    "scope": {"local", "repo", "external"},
    "mutability": {"read_only", "mutating"},
    "provenance": {"human", "generated", "imported"},
    "recoverability": {"reversible", "compensable", "irreversible"},
    "actionability": {"informational", "actionable"},
}

_ENSURE = """
CREATE TABLE IF NOT EXISTS capability_archive (
    id             INTEGER PRIMARY KEY,
    name           TEXT NOT NULL,
    kind           TEXT NOT NULL,
    version        INTEGER NOT NULL,
    ref            TEXT NOT NULL,               -- pointer to the real artifact (path / id / tool name)
    content_hash   TEXT NOT NULL,               -- sha256 of content — the version fingerprint (drift detection)
    authority      TEXT NOT NULL,
    scope          TEXT NOT NULL,
    mutability     TEXT NOT NULL,
    provenance     TEXT NOT NULL,
    recoverability TEXT NOT NULL,
    actionability  TEXT NOT NULL,
    ts             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE(name, version)
);
CREATE INDEX IF NOT EXISTS ix_cap_name ON capability_archive(name);
CREATE INDEX IF NOT EXISTS ix_cap_kind ON capability_archive(kind);
"""


def _hash(content: str) -> str:
    return hashlib.sha256((content or "").encode("utf-8")).hexdigest()


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def _validate(kind: str, axes: dict) -> dict:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}, got {kind!r}")
    missing = [a for a in AXES if not (axes.get(a) or "").strip()]
    if missing:
        raise ValueError(f"all six provenance axes are required; missing/empty: {missing}")
    clean = {}
    for a in AXES:
        v = axes[a].strip().lower()
        if v not in _ALLOWED[a]:
            raise ValueError(f"axis {a}={v!r} not in {sorted(_ALLOWED[a])}")
        clean[a] = v
    return clean


def register(conn: sqlite3.Connection, name: str, kind: str, ref: str, content: str, axes: dict) -> dict:
    """Register a capability. If `content` is unchanged from the latest version, this is idempotent (returns the
    existing latest). Otherwise a NEW version is appended (lineage preserved). All six axes are required + validated.

    Race-safe: the version number is computed ATOMICALLY inside the INSERT (COALESCE(MAX(version),0)+1) rather than
    read-then-write, and a bounded retry (rollback + recompute) absorbs the residual UNIQUE(name,version) collision
    when two agents register the same name concurrently — the same concern deadends.record handles via ON CONFLICT
    (this store is exposed as an MCP tool under the repo's default parallel-agent workflow)."""
    ensure(conn)
    name, ref = (name or "").strip(), (ref or "").strip()
    if not name or not ref:
        raise ValueError("name and ref are required")
    clean = _validate(kind, axes)
    h = _hash(content)
    for _attempt in range(10):
        cur = latest(conn, name)
        if cur and cur["content_hash"] == h:
            return cur                               # unchanged → idempotent, no new version
        try:
            conn.execute(
                "INSERT INTO capability_archive (name, kind, version, ref, content_hash, authority, scope, "
                "mutability, provenance, recoverability, actionability) "
                "SELECT ?, ?, COALESCE(MAX(version),0)+1, ?, ?, ?, ?, ?, ?, ?, ? "
                "FROM capability_archive WHERE name=?",
                (name, kind, ref, h, clean["authority"], clean["scope"], clean["mutability"],
                 clean["provenance"], clean["recoverability"], clean["actionability"], name))
        except sqlite3.IntegrityError:
            conn.rollback()                          # another writer took this version slot → re-read + retry
            continue
        return latest(conn, name)
    raise RuntimeError(f"capability.register: exceeded retries under write contention for {name!r}")


def _row(r) -> dict:
    cols = ("id", "name", "kind", "version", "ref", "content_hash", "authority", "scope", "mutability",
            "provenance", "recoverability", "actionability", "ts")
    return dict(zip(cols, r))


_SELECT = ("SELECT id, name, kind, version, ref, content_hash, authority, scope, mutability, provenance, "
           "recoverability, actionability, ts FROM capability_archive")


def latest(conn: sqlite3.Connection, name: str) -> dict | None:
    """The current (highest-version) entry for a capability, or None."""
    ensure(conn)
    r = conn.execute(_SELECT + " WHERE name=? ORDER BY version DESC LIMIT 1", (name,)).fetchone()
    return _row(r) if r else None


def history(conn: sqlite3.Connection, name: str) -> list[dict]:
    """Full version lineage for a capability, oldest first (for replay / drift audit)."""
    ensure(conn)
    return [_row(r) for r in conn.execute(_SELECT + " WHERE name=? ORDER BY version ASC", (name,)).fetchall()]


def search(conn: sqlite3.Connection, kind: str | None = None, **axis_filters) -> list[dict]:
    """Latest version of each capability, filtered by kind and/or any provenance axis (e.g. recoverability=
    'irreversible', authority='auto'). The searchable, provenance-tagged catalog view."""
    ensure(conn)
    rows = [_row(r) for r in conn.execute(
        _SELECT + " a WHERE version = (SELECT MAX(version) FROM capability_archive b WHERE b.name=a.name)"
    ).fetchall()]
    if kind is not None:
        rows = [r for r in rows if r["kind"] == kind]
    for axis, want in axis_filters.items():
        if axis in AXES and want is not None:
            rows = [r for r in rows if r[axis] == str(want).strip().lower()]
    return sorted(rows, key=lambda r: (r["kind"], r["name"]))


def sync_dead_ends(conn: sqlite3.Connection) -> int:
    """Unify negative-knowledge INTO the archive: register each FUNDAMENTAL dead-end as a kind='dead_end'
    capability (informational, read_only, non-recoverable-N/A → recoverability='irreversible' as a known dead path).
    Idempotent per dead-end (keyed by its id + why_failed hash). Returns how many were added/updated."""
    ensure(conn)
    from ambient.store import deadends
    deadends.ensure(conn)                            # robust if dead_ends hasn't been created yet (→ 0 synced)
    rows = conn.execute(
        "SELECT id, task_signature, approach, why_failed FROM dead_ends WHERE fundamental=1").fetchall()
    n = 0
    for did, sig, approach, why in rows:
        name = f"dead_end:{did}"
        before = latest(conn, name)
        register(conn, name, "dead_end", ref=f"dead_ends#{did}",
                 content=f"{sig}\n{approach}\n{why}",
                 axes={"authority": "human", "scope": "local", "mutability": "read_only",
                       "provenance": "generated", "recoverability": "irreversible",
                       "actionability": "informational"})
        if latest(conn, name) != before:
            n += 1
    return n
