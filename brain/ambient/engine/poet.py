"""POET — the goldilocks self-curriculum (Deeper Dream, Pillar 1).

The system generates its OWN escalating curriculum. A challenge is admitted to the active curriculum only if it sits
in the GOLDILOCKS band — the current system solves it SOMETIMES but not TRIVIALLY (Minimal Criterion Coevolution):

    solve_score <= MIN_SOLVE  → UNSOLVED   (too hard right now — parked, not worked on until capability rises)
    MIN_SOLVE < score < MAX   → ACTIVE     (the productive zone — this is what to practise on)
    solve_score >= MAX_SOLVE  → TOO_EASY   (nothing left to learn — retired)

As solutions improve, an active challenge's solve-rate climbs; once it crosses MAX_SOLVE it GRADUATES — and a
graduated challenge is the seed for a harder mutation (escalation). Transfer (a solution from one challenge solving
another) is the stepping-stone mechanic. This engine is the MCC gate + graduation; challenge GENERATION (mutating a
graduate into a harder task) is the model step in production — grounded here by requiring the solve_score to be a
MEASURED solve-rate from the verifier, never self-report. Model-free.
"""

from __future__ import annotations

import math
import sqlite3

from ambient.store import curriculum

MIN_SOLVE = 0.15          # below this the system basically can't do it yet → park as unsolved (don't grind on it)
MAX_SOLVE = 0.85          # above this it's mastered → graduate (nothing left to learn)


def _rate(solve_score) -> float:
    """A measured solve-rate must be a finite number in [0,1] — a NaN would silently mis-band as 'active' (NaN
    comparisons are all False), so reject it here rather than let junk into the working set."""
    s = float(solve_score)
    if not math.isfinite(s) or not 0.0 <= s <= 1.0:
        raise ValueError(f"solve_score must be a measured rate in [0,1], got {solve_score!r}")
    return s


def band(solve_score: float) -> str:
    """The goldilocks classification of a measured solve-rate."""
    solve_score = _rate(solve_score)
    if solve_score <= MIN_SOLVE:
        return "unsolved"
    if solve_score >= MAX_SOLVE:
        return "too_easy"
    return "active"


def admit(conn: sqlite3.Connection, challenge: str, solve_score: float, parent_id: int | None = None) -> dict:
    """Offer a challenge to the curriculum. It's admitted ACTIVE only if its MEASURED solve-rate is in the goldilocks
    band; otherwise it's stored as unsolved (too hard) or too_easy (mastered) and is NOT part of the working set.
    Returns {id, status, in_curriculum}."""
    if not 0.0 <= float(solve_score) <= 1.0:
        raise ValueError("solve_score must be a measured rate in [0,1]")
    status = band(solve_score)
    cid = curriculum.add(conn, challenge, status, solve_score, parent_id)
    return {"id": cid, "status": status, "in_curriculum": status == "active"}


def record_solution(conn: sqlite3.Connection, challenge_id: int, solution: str, score: float,
                    new_solve_score: float | None = None) -> dict:
    """Record a solution attempt. Updates the challenge's best if strictly better, and RE-BANDS it on the latest
    measured solve-rate — so a challenge that has become easy GRADUATES out of the active set (coevolution). Returns
    {best_updated, status, graduated}."""
    ch = curriculum.get(conn, challenge_id)
    if not ch:
        raise ValueError(f"no challenge #{challenge_id}")
    best_updated = curriculum.update_best(conn, challenge_id, solution, score)
    graduated = False
    status = ch["status"]
    if new_solve_score is not None:
        new_band = band(new_solve_score)
        # 'graduated' is the meaningful transition: an ACTIVE challenge that is now mastered leaves the working set.
        status = "graduated" if (ch["status"] == "active" and new_band == "too_easy") else new_band
        graduated = status == "graduated"
        curriculum.set_status(conn, challenge_id, status, new_solve_score)
    return {"best_updated": best_updated, "status": status, "graduated": graduated}


def working_set(conn: sqlite3.Connection) -> list[dict]:
    """The active goldilocks challenges — what the system should practise on now."""
    return curriculum.by_status(conn, "active")


def graduates(conn: sqlite3.Connection) -> list[dict]:
    """Mastered challenges — each is a seed for a harder mutation (the escalation frontier)."""
    return curriculum.by_status(conn, "graduated")


def reconsider(conn: sqlite3.Connection, challenge_id: int, solve_score: float) -> dict:
    """Re-band a parked (unsolved) or graduated challenge on a fresh measured solve-rate — e.g. a previously-too-hard
    challenge may re-enter the active set once capability has risen. Returns {status, in_curriculum}."""
    if not curriculum.get(conn, challenge_id):
        raise ValueError(f"no challenge #{challenge_id}")
    status = band(solve_score)
    curriculum.set_status(conn, challenge_id, status, solve_score)
    return {"status": status, "in_curriculum": status == "active"}
