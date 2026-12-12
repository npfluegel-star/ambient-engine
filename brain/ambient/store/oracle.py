"""Sealed-oracle registry — the ground-truth half of the promote gate (Deeper Dream, Pillar 5).

The user already has the TASTE oracle (his judgment). The missing organ for safe 24/7 promotion is an UNFAKEABLE
ground-truth oracle — Kitchen Loop's "Unbeatable Tests": an acceptance check a candidate cannot game because it
(a) was authored by someone/something OTHER than the candidate, and (b) was SEALED — its exact content pinned by
hash — BEFORE the candidate did its work, so the candidate could neither weaken it (AlphaVerus reward-hacking) nor
tune itself to it. This store is that seal: per capability, the oracle reference, WHO authored it, and the hash of
its content at seal time. The promote gate (engine.promote_gate) reads this to admit or reject a promotion.

Model-free. One row per capability. Sealing is append-only in spirit — re-sealing a capability is an explicit,
audited act (a new hash + author), never a silent overwrite the candidate could trigger.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3

_ENSURE = """
CREATE TABLE IF NOT EXISTS sealed_oracle (
    capability     TEXT PRIMARY KEY,
    oracle_ref     TEXT NOT NULL,               -- what the oracle IS (test path / spec id / checker name)
    author         TEXT NOT NULL,               -- WHO authored it — must differ from the candidate it judges
    content_hash   TEXT NOT NULL,               -- sha256 of the oracle content, pinned at seal time
    sealed_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    notes          TEXT
);
"""


def content_hash(content: str) -> str:
    """Deterministic sha256 of oracle content — the fingerprint sealed at commit time and re-checked at admit."""
    return hashlib.sha256((content or "").encode("utf-8")).hexdigest()


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def seal(conn: sqlite3.Connection, capability: str, oracle_ref: str, author: str,
         content: str, notes: str | None = None) -> dict:
    """Seal a ground-truth oracle for a capability: pin its content hash + author NOW, before any candidate runs.
    Re-sealing replaces the prior seal (an explicit, audited act). Returns the sealed record."""
    ensure(conn)
    for name, val in (("capability", capability), ("oracle_ref", oracle_ref), ("author", author)):
        if not (val or "").strip():
            raise ValueError(f"{name} is required")
    h = content_hash(content)
    conn.execute(
        "INSERT INTO sealed_oracle (capability, oracle_ref, author, content_hash, notes) VALUES (?,?,?,?,?) "
        "ON CONFLICT(capability) DO UPDATE SET oracle_ref=excluded.oracle_ref, author=excluded.author, "
        "content_hash=excluded.content_hash, notes=excluded.notes, "
        "sealed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')",
        (capability.strip(), oracle_ref.strip(), author.strip(), h, notes))
    return get(conn, capability)


MAX_ORACLE_BYTES = 4 * 1024 * 1024      # an oracle is a test file, not a corpus — refuse to hash something huge


def read_ref(sealed: dict, base_dir: str | None = None) -> dict:
    """THE TRUSTED READER. `promote_gate.admit` re-hashes an oracle's CURRENT content, and its whole guarantee
    collapses if that content is supplied by the candidate being judged (it would just hand back the sealed bytes
    while the on-disk oracle sits gutted). So the content must be sourced by a trusted party, from the sealed
    `oracle_ref` itself. That is this function: it lives in the STORE layer and is called only from the privileged
    edges (the MCP server and bin/flower-merge) — NEVER from engine/flower.py, which stays filesystem-free.

    Returns {ok, content, path, error}. Fail-closed: an absent seal, a relative ref with no base_dir, a ref that
    escapes base_dir, a non-file, an oversized file, or any read error → ok=False and content=None.
    """
    if not sealed:
        return {"ok": False, "content": None, "path": None, "error": "no sealed oracle"}
    ref = (sealed.get("oracle_ref") or "").strip()
    if not ref:
        return {"ok": False, "content": None, "path": None, "error": "sealed oracle has no oracle_ref"}
    if os.path.isabs(ref):
        path = os.path.realpath(ref)
    else:
        if not base_dir:
            return {"ok": False, "content": None, "path": ref,
                    "error": f"oracle_ref {ref!r} is relative and no base_dir was given — cannot source the "
                             "oracle from a trusted location (fail-closed)"}
        root = os.path.realpath(base_dir)
        path = os.path.realpath(os.path.join(root, ref))
        if path != root and not path.startswith(root + os.sep):
            return {"ok": False, "content": None, "path": path,
                    "error": f"oracle_ref {ref!r} escapes the trusted base dir (fail-closed)"}
    if not os.path.isfile(path):
        return {"ok": False, "content": None, "path": path,
                "error": f"sealed oracle_ref does not exist at {path} — cannot verify it is untampered "
                         "(fail-closed)"}
    try:
        if os.path.getsize(path) > MAX_ORACLE_BYTES:
            return {"ok": False, "content": None, "path": path, "error": "oracle file is implausibly large"}
        with open(path, encoding="utf-8") as fh:
            return {"ok": True, "content": fh.read(), "path": path, "error": None}
    except OSError as e:
        return {"ok": False, "content": None, "path": path, "error": f"could not read oracle: {e}"}


def get(conn: sqlite3.Connection, capability: str) -> dict | None:
    """The sealed-oracle record for a capability (or None if none is sealed)."""
    ensure(conn)
    row = conn.execute(
        "SELECT capability, oracle_ref, author, content_hash, sealed_at, notes FROM sealed_oracle "
        "WHERE capability=?", (capability,)).fetchone()
    if not row:
        return None
    return {"capability": row[0], "oracle_ref": row[1], "author": row[2], "content_hash": row[3],
            "sealed_at": row[4], "notes": row[5]}
