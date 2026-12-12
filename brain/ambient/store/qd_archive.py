"""Positive quality-diversity archive — MAP-Elites (Deeper Dream, Pillar 1).

dead_ends records the NEGATIVE knowledge (what failed). This is the POSITIVE half: the best VERIFIED solution per
behavioural niche. A behavioural descriptor discretises a solution into a CELL; each cell keeps only its ELITE (the
highest-fitness verified solution for that niche). Keeping one elite PER CELL — instead of one global best — stops
the system collapsing to a single style, preserves diverse stepping-stones, and (feeding POET) lets it build its own
escalating curriculum from what already works.

The non-negotiable: ONLY a VERIFIED solution may become an elite (fitness must come from the grounded oracle / the
promote gate, never self-report) — an archive of unverified 'bests' would just launder the generator's own claims.
A new solution replaces a cell's elite only if it is verified AND strictly fitter. Model-free. One row per cell.
"""

from __future__ import annotations

import math
import sqlite3

_ENSURE = """
CREATE TABLE IF NOT EXISTS qd_elites (
    cell        TEXT PRIMARY KEY,               -- the behavioural-descriptor cell id (caller-discretised)
    descriptor  TEXT,                           -- optional human-readable descriptor of the niche
    solution    TEXT NOT NULL,                  -- the elite solution (ref / content / id)
    fitness     REAL NOT NULL,                  -- its measured, VERIFIED fitness
    source_ref  TEXT,                           -- provenance (e.g. a promote-gate ledger id)
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def deposit(conn: sqlite3.Connection, cell: str, solution: str, fitness: float, verified: bool,
            descriptor: str | None = None, source_ref: str | None = None) -> dict:
    """Try to place a solution as the elite of its cell. Rejected unless `verified` (only grounded solutions may
    become elites — fail-closed). Admitted only if the cell is empty OR this solution is strictly fitter than the
    incumbent. Returns {admitted, cell, replaced, incumbent_fitness}."""
    ensure(conn)
    if not (cell or "").strip() or not (solution or "").strip():
        raise ValueError("cell and solution are required")
    # non-finite fitness (NaN/inf) makes the strictly-fitter comparison UNSOUND — NaN <= x is always False, so a NaN
    # would slip past the guard and (per schema) crash on insert. Reject malformed fitness up front, like poet.admit.
    if not math.isfinite(float(fitness)):
        raise ValueError(f"fitness must be a finite number (a measured value), got {fitness!r}")
    if verified is not True:            # STRICT: a truthy non-bool (1, 'yes') must not launder an unverified elite
        return {"admitted": False, "cell": cell, "reason": "unverified — only a verified solution may become an "
                "elite (fitness must come from the grounded oracle, not self-report)"}
    row = conn.execute("SELECT fitness FROM qd_elites WHERE cell=?", (cell,)).fetchone()
    incumbent = row[0] if row else None
    if incumbent is not None and float(fitness) <= incumbent:
        return {"admitted": False, "cell": cell, "replaced": False, "incumbent_fitness": incumbent,
                "reason": f"not fitter than the incumbent elite ({fitness} <= {incumbent})"}
    conn.execute(
        "INSERT INTO qd_elites (cell, descriptor, solution, fitness, source_ref) VALUES (?,?,?,?,?) "
        "ON CONFLICT(cell) DO UPDATE SET descriptor=excluded.descriptor, solution=excluded.solution, "
        "fitness=excluded.fitness, source_ref=excluded.source_ref, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')",
        (cell.strip(), descriptor, solution.strip(), float(fitness), source_ref))
    return {"admitted": True, "cell": cell, "replaced": incumbent is not None, "incumbent_fitness": incumbent}


def _row(r) -> dict:
    return {"cell": r[0], "descriptor": r[1], "solution": r[2], "fitness": r[3], "source_ref": r[4],
            "updated_at": r[5]}


_SELECT = "SELECT cell, descriptor, solution, fitness, source_ref, updated_at FROM qd_elites"


def elite(conn: sqlite3.Connection, cell: str) -> dict | None:
    ensure(conn)
    r = conn.execute(_SELECT + " WHERE cell=?", (cell,)).fetchone()
    return _row(r) if r else None


def elites(conn: sqlite3.Connection) -> list[dict]:
    """The whole illuminated map — every cell's elite, fittest first."""
    ensure(conn)
    return [_row(r) for r in conn.execute(_SELECT + " ORDER BY fitness DESC").fetchall()]


def coverage(conn: sqlite3.Connection) -> int:
    """How many behavioural cells are filled — the diversity the archive has illuminated."""
    ensure(conn)
    return conn.execute("SELECT COUNT(*) FROM qd_elites").fetchone()[0]


def best(conn: sqlite3.Connection) -> dict | None:
    """The single fittest elite across all cells (the global best — but the whole map is the point, not this)."""
    ensure(conn)
    r = conn.execute(_SELECT + " ORDER BY fitness DESC LIMIT 1").fetchone()
    return _row(r) if r else None
