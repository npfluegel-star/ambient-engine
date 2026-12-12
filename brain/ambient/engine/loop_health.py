"""Loop-health guard (Autonomous Loop, Phase 0) — the non-termination + thrash halt.

The budget breaker (`engine/budget.py`) stops runaway SPEND; this stops runaway ITERATION: a loop that never
converges, or that keeps re-attempting the same failing approach. Model-free.

The thrash heuristic is re-homed from `corner/detectors.py::d_stop_flogging` — there it watches THE USER re-prompting a
stuck model; here it watches the LOOP re-attempting a stuck task (K consecutive near-duplicate FAILED attempt
descriptions → the loop is flogging a dead approach; halt + escalate rather than burn budget on paraphrases). This
complements `store/deadends.py` (which records dead moves) and `engine/evolve.py::converged` (which stops the
evolution SEARCH on a score plateau) — those are soft; this is the hard iteration stop.
"""

from __future__ import annotations

DEFAULT_MAX_ITERATIONS = 50     # a single run should decompose to far fewer work-items than this
THRASH_MIN = 3                  # K consecutive near-identical failed attempts = flogging
THRASH_SIM = 0.6                # jaccard similarity for "the same failed attempt again"


# Common words + the action verbs that show up in almost EVERY attempt description ("fix the parser", "add the
# store") — counting them inflates similarity between substantively-distinct attempts and false-halts a healthy loop
# (audit re-verify: 3 distinct short attempts sharing stopwords hit jaccard 0.6). Similarity should reflect CONTENT.
_STOP = frozenset((
    "the a an of to in on at and or for with by it is be that this from into as fix add update change make build "
    "create write refactor implement do try attempt again once more retry the".split()))


def _jaccard(a: str, b: str) -> float:
    ta = {w for w in (a or "").lower().split() if w not in _STOP}
    tb = {w for w in (b or "").lower().split() if w not in _STOP}
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


THRASH_WINDOW = 6               # trailing attempts examined for the anchored (non-consecutive) check


def is_thrashing(recent_failed_attempts: list[str], min_run: int = THRASH_MIN, sim: float = THRASH_SIM,
                 window: int = THRASH_WINDOW) -> bool:
    """True if the loop keeps re-trying the same failing approach. Two detectors (either trips):
      (a) CONSECUTIVE: `min_run` near-identical attempts in a row.
      (b) ANCHORED/WINDOWED: within the trailing `window`, at least `min_run` attempts are near-duplicates of the
          latest attempt — catches ALTERNATING evasion (A,filler,A,filler,A) that (a) alone misses (audit gap #3).
    Caller passes only FAILED attempts (a passing attempt ends the item, so it never reaches here). A non-string
    entry is coerced to str (defensive — a breaker must not CRASH on malformed input; audit found a dict entry
    raised out of the uncaught next_step path)."""
    atts = [s for s in (str(a) for a in (recent_failed_attempts or [])) if s.strip()]
    if len(atts) < min_run:
        return False
    run = 1
    for i in range(1, len(atts)):
        if _jaccard(atts[i - 1], atts[i]) >= sim:
            run += 1
            if run >= min_run:
                return True
        else:
            run = 1
    recent = atts[-max(window, min_run):]
    anchor = recent[-1]
    if sum(1 for a in recent if _jaccard(a, anchor) >= sim) >= min_run:
        return True
    return False


def should_halt(iterations: int, recent_failed_attempts: list[str] | None = None, *,
                max_iterations: int = DEFAULT_MAX_ITERATIONS) -> dict:
    """Whether the loop must STOP for a progress-failure reason (not spend — that's engine.budget). Returns
    {halt: bool, reason: str|None}. FAIL-CLOSED on a bad iteration count (negative/None → halt)."""
    try:
        fv = float(iterations)
    except (TypeError, ValueError):
        return {"halt": True, "reason": "iteration count unreadable → fail-closed halt"}
    if fv != fv or fv < 0:                         # NaN or negative (incl. -0.5, which int() would truncate to 0)
        return {"halt": True, "reason": "iteration count negative/NaN → fail-closed halt"}
    it = int(fv)
    if it >= max_iterations:
        return {"halt": True, "reason": f"max iterations reached ({it}/{max_iterations})"}
    if is_thrashing(recent_failed_attempts or []):
        n = len(recent_failed_attempts or [])
        return {"halt": True, "reason": f"thrashing — {n} near-identical failed attempts in a row"}
    return {"halt": False, "reason": None}
