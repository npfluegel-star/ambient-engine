"""Per-outward-class velocity cap (sliding-window rate limiter) — the last line of defense against a runaway
money-making agent hammering an outward action-class faster than a human intended.

FAIL-CLOSED BY CONSTRUCTION, on the two axes an independent adversarial review found broken in a prior version:

1. NON-MONOTONIC TIME. A naive sliding window keyed purely off the CALLER-supplied `now` fails OPEN the moment
   `now` moves backwards (a clock step, an out-of-order call, a caller bug): querying `(now-window, now]` against
   a `now` earlier than recently-recorded activity simply MISSES those records, undercounts, and grants past cap.
   This module never trusts a bare `now`. Inside the SAME locked transaction as the count/insert, it reads the
   high-water-mark — the largest timestamp already recorded for the class (== MAX(ts), so there is no separate
   counter that can drift out of sync with the table) — and evaluates the window against
   `effective_now = max(now, high_water_mark)`. Because the high-water-mark only ever grows, the counted window
   can never shrink below the newest real activity: a backwards clock step, or any out-of-order `now`, can only
   make the decision the SAME or STRICTER, never looser. Every granted action is also RECORDED at the CLAMPED
   `effective_now` (not the raw, possibly-backwards `now`), so stored timestamps stay monotonic per class and the
   invariant holds across repeated out-of-order calls, not just the first one.

2. TOCTOU. A SELECT-COUNT followed by an INSERT, with no lock held in between, lets two concurrent callers both
   observe `count < cap` and both insert — cap+1. Every `allow()` runs its count-then-insert inside a single
   `BEGIN IMMEDIATE` transaction, which acquires SQLite's write lock BEFORE the SELECT runs. A second concurrent
   `allow()` on the same database blocks (up to the connection's `busy_timeout`) until the first COMMITs or
   ROLLBACKs, so the check-and-record is atomic: no two callers can ever observe the same pre-insert count and
   both be granted.

DEFAULT-DENY: any bad input (non-finite `now`, non-positive/non-numeric `cap` or `window_seconds`, empty
`action_class`) or DB/lock error is treated as cap 0 and returns False WITHOUT recording anything. This module
never raises out of `allow()` / `count_in_window()` — a caller mistake or a wedged database degrades to "deny",
never to "permit". Model-free; sqlite via the project's connection conventions (see store/db.py, store/actuator.py).
"""

from __future__ import annotations

import math
import sqlite3

_ENSURE = """
CREATE TABLE IF NOT EXISTS rate_limit_actions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    action_class TEXT NOT NULL,
    ts           REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rate_limit_class_ts ON rate_limit_actions(action_class, ts);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def _norm_class(action_class) -> str:
    if not isinstance(action_class, str):
        return ""
    return action_class.strip().lower()


def _finite_float(x) -> float | None:
    """Coerce to a finite float, else None (the fail-closed signal for a bad numeric input)."""
    if isinstance(x, bool):  # bool is an int subclass — reject explicitly, it's never a real cap/window/now
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return f


def _high_water_mark(conn: sqlite3.Connection, action_class: str) -> float:
    """The largest timestamp already recorded for this class (0.0 if none). Deliberately derived from
    MAX(ts) rather than a separate counter column, so there is nothing that can drift out of sync with
    the actions table itself. MUST be read inside the write-locked transaction (see allow())."""
    row = conn.execute(
        "SELECT MAX(ts) FROM rate_limit_actions WHERE action_class=?", (action_class,)
    ).fetchone()
    if row is None or row[0] is None:
        return 0.0
    return float(row[0])


def count_in_window(conn: sqlite3.Connection, action_class: str, now, window_seconds) -> int:
    """How many actions are recorded for `action_class` in the trailing `window_seconds` up to `now` —
    clamped against the class's high-water-mark so a backwards/out-of-order `now` can never undercount
    real recent activity (see module docstring, defect #1). Read-only: bad input or a DB error returns 0
    rather than raising — `count_in_window` is for introspection, `allow()` is the enforcement point."""
    ac = _norm_class(action_class)
    now_f = _finite_float(now)
    window_f = _finite_float(window_seconds)
    if not ac or now_f is None or window_f is None or window_f <= 0:
        return 0
    try:
        ensure(conn)
        hwm = _high_water_mark(conn, ac)
        eff_now = max(now_f, hwm)
        window_start = eff_now - window_f
        row = conn.execute(
            "SELECT COUNT(*) FROM rate_limit_actions WHERE action_class=? AND ts>? AND ts<=?",
            (ac, window_start, eff_now),
        ).fetchone()
        return int(row[0]) if row is not None and row[0] is not None else 0
    except sqlite3.Error:
        return 0


def allow(conn: sqlite3.Connection, action_class: str, now, cap, window_seconds) -> bool:
    """Record one occurrence of `action_class` IF AND ONLY IF doing so keeps the count within `cap`
    over the trailing `window_seconds` window ending at the clock-clamped `now`. Returns True only when
    the action was actually granted AND recorded; False (deny, nothing recorded) in every other case,
    including bad input, a non-positive/garbage cap or window, and any DB or lock error. See the module
    docstring for the fail-closed monotonic-time (defect #1) and atomic-transaction (defect #2, TOCTOU)
    guarantees this makes."""
    ac = _norm_class(action_class)
    now_f = _finite_float(now)
    cap_f = _finite_float(cap)
    window_f = _finite_float(window_seconds)
    if not ac or now_f is None or cap_f is None or window_f is None:
        return False
    cap_i = int(cap_f)  # clamp: a nonsensical (<=0) cap denies everything, never "unlimited"
    if cap_i <= 0 or window_f <= 0:
        return False

    try:
        ensure(conn)
    except sqlite3.Error:
        return False

    try:
        # Acquire the write lock BEFORE the SELECT (defect #2). A concurrent allow() on this DB
        # blocks here (up to busy_timeout) rather than racing the read.
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.Error:
        # Couldn't get the write lock (contended/busy/closed) -> fail CLOSED, never open.
        return False

    try:
        hwm = _high_water_mark(conn, ac)
        eff_now = max(now_f, hwm)  # defect #1: never let a backwards `now` shrink the real window
        window_start = eff_now - window_f
        row = conn.execute(
            "SELECT COUNT(*) FROM rate_limit_actions WHERE action_class=? AND ts>? AND ts<=?",
            (ac, window_start, eff_now),
        ).fetchone()
        cnt = int(row[0]) if row is not None and row[0] is not None else cap_i  # missing row -> assume worst case
        if cnt >= cap_i:
            conn.execute("ROLLBACK")
            return False
        # Record at the CLAMPED effective time (not the raw, possibly-backwards `now`) so stored
        # timestamps stay monotonic per class and the high-water-mark invariant holds across
        # repeated out-of-order calls, not just the first one.
        conn.execute(
            "INSERT INTO rate_limit_actions (action_class, ts) VALUES (?, ?)", (ac, eff_now)
        )
        conn.execute("COMMIT")
        return True
    except sqlite3.Error:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        return False
