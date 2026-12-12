"""Budget circuit-breaker (Autonomous Loop, Phase 0) — the HARD halt the loop MUST poll every iteration.

Before this, the scope/cost signal only ESCALATED (nagged the user); nothing STOPPED a run. For an autonomous loop that
is the #1 runaway risk. This is the breaker: `budget_exhausted(run_id)` returns exhausted=True the moment a run
crosses ANY cap — cumulative files / actions / tokens / dollars / wall-clock — and the driver must HALT (not
escalate) on True.

Two-tier by design: `engine/checkpoint.py`'s scope axis ESCALATES at low caps (15 files / 40 actions / 400k tokens —
"tell the user"); this breaker HALTS at higher caps ("stop the run"). A run should hit the escalate nag long before the
hard halt.

FAIL-CLOSED: if spend cannot be CONFIRMED under budget — garbage caps, a read error, an unparseable brace — this
returns exhausted=True. A breaker that cannot verify safety must trip. The driver reconciles the ledger against the
HARNESS-measured subagent token telemetry (the Agent tool's returned usage), not the builder's self-claim, so the
metering is independent of the thing being metered.

Caps come from the run's brace (`thresholds`, per-run override) or the module defaults. Dollar spend =
tokens·USD_PER_1K/1000; the token→$ rate is configurable via AMBIENT_USD_PER_1K_TOKENS. Model-free.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from typing import Any

from ambient.store import brace as brace_store, checkpoint_ledger

# HARD-halt defaults — deliberately well ABOVE checkpoint.py's escalate caps (15/40/400k) so the loop nags first,
# halts last. A brace overrides any of these per-run via its `thresholds` JSON.
DEFAULT_FILES_CAP = 60
DEFAULT_ACTIONS_CAP = 200
DEFAULT_TOKENS_CAP = 5_000_000
DEFAULT_USD_CAP = 20.0
DEFAULT_WALLCLOCK_SECS = 6 * 3600            # 6h
_CLOCK_SKEW_TOLERANCE_SECS = 300             # a future created_at beyond this = clock anomaly → fail closed

# GLOBAL/DAILY ceiling across ALL runs+blooms (The Flower, F0). The per-run breaker can't see cross-bloom spend; with
# fully-auto blooming (no human veto) this is the sole global control, so it is deliberately conservative + fail-closed.
GLOBAL_DAILY_TOKENS_CAP = 20_000_000         # ~$180 at the blended rate — a hard day ceiling for the whole flower
GLOBAL_DAILY_USD_CAP = 100.0
GLOBAL_DAILY_BLOOMS_CAP = 40                  # a runaway auto-bloomer can't open more than this many blooms/day

# Blended token→dollar estimate (input+output, mixed tiers). Override for precision; only used for the $ cap.
# CLAMPED POSITIVE (audit fail-open #4): a 0/negative/garbage env override would silently disable the $ cap, so a
# non-positive or unparseable rate falls back to the default — the $ axis can never be neutered by misconfiguration.
_DEFAULT_USD_RATE = 0.009


def _positive_rate() -> float:
    try:
        r = float(os.environ.get("AMBIENT_USD_PER_1K_TOKENS", _DEFAULT_USD_RATE))
    except (TypeError, ValueError):
        return _DEFAULT_USD_RATE
    return r if (r == r and r > 0 and r != float("inf")) else _DEFAULT_USD_RATE


USD_PER_1K_TOKENS = _positive_rate()

# A cap this many times ABOVE the module default is almost certainly a typo / bad serialization / unit bug, not an
# intentional limit — treat it as garbage and fall back to the safe default (audit fail-open #1: a huge-but-finite
# cap like 1e40 used to pass and silently disable the breaker). To genuinely raise a hard cap, raise the default here.
MAX_CAP_MULTIPLE = 100

# brace.thresholds keys the breaker reads (distinct from the scope_* keys checkpoint uses for the ESCALATE nag)
_CAP_KEYS = {
    "files": ("halt_files_cap", DEFAULT_FILES_CAP),
    "actions": ("halt_actions_cap", DEFAULT_ACTIONS_CAP),
    "tokens": ("halt_tokens_cap", DEFAULT_TOKENS_CAP),
    "usd": ("halt_usd_cap", DEFAULT_USD_CAP),
    "wall_clock_secs": ("wall_clock_secs", DEFAULT_WALLCLOCK_SECS),
}


def _pos_num(v: Any, default: float) -> float:
    """A cap must be a POSITIVE finite number within a sane range; anything else (None, str, list, 0, negative, NaN,
    inf, bool, OR an absurdly-large finite value) → default. A garbage cap must never become a permissive (huge/
    absent) limit NOR a false-halting tiny one — it falls back to the safe default."""
    if isinstance(v, bool):                      # bool is an int subclass; True→1 would be an absurd 1-unit cap
        return float(default)
    try:
        f = float(v)
    except (TypeError, ValueError):
        return float(default)
    if f != f or f in (float("inf"), float("-inf")) or f <= 0:    # NaN / inf / non-positive
        return float(default)
    if f > default * MAX_CAP_MULTIPLE:                            # huge-but-finite → treat as garbage, not a real cap
        return float(default)
    return f


def caps(conn: sqlite3.Connection, run_id: str) -> dict[str, float]:
    """Resolved hard caps for a run: brace override if present+valid, else the module default (fail-safe on garbage)."""
    try:
        th = brace_store.thresholds(conn, run_id) or {}
    except Exception:
        th = {}
    out = {}
    for name, (key, default) in _CAP_KEYS.items():
        out[name] = _pos_num(th.get(key), default)
    return out


def _elapsed_secs(conn: sqlite3.Connection, run_id: str, now: datetime | None) -> float | None:
    """Seconds since the run's brace was created. Returns None ONLY when there is genuinely no brace/timestamp
    (wall-clock legitimately N/A). If a brace EXISTS but its timestamp is unparseable, this RAISES — so
    budget_exhausted's fail-closed handler trips (audit fail-open #2: a corrupt created_at must not silently drop
    the wall-clock cap; 'cannot confirm elapsed' is a confirmation failure → halt)."""
    b = brace_store.get(conn, run_id)
    if not b or not b.get("created_at"):
        return None                                          # no run start recorded → wall-clock N/A (soft)
    # a brace with a timestamp MUST parse; a failure here propagates to the fail-closed outer handler
    start = datetime.fromisoformat(str(b["created_at"]).replace("Z", "+00:00"))
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    cur = now or datetime.now(timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=timezone.utc)
    delta = (cur - start).total_seconds()
    # A start meaningfully in the FUTURE means elapsed can't be confirmed (clock anomaly) — fail closed, same as an
    # unparseable timestamp (audit re-verify: max(0.0,…) used to clamp this to 0 and neuter the wall-clock cap). A
    # small negative (sub-tolerance jitter / a slightly-behind `now`) clamps to 0 as before.
    if delta < -_CLOCK_SKEW_TOLERANCE_SECS:
        raise ValueError(f"brace created_at is {-delta:.0f}s in the future — clock anomaly, cannot confirm elapsed")
    return max(0.0, delta)


def usd_spent(tokens: int) -> float:
    return round(max(0, int(tokens)) / 1000.0 * USD_PER_1K_TOKENS, 4)


def budget_exhausted(conn: sqlite3.Connection, run_id: str, *, now: datetime | None = None) -> dict[str, Any]:
    """The hard breaker. Returns {exhausted, breaches, spend, caps}. exhausted=True → the driver MUST halt the run
    (record + escalate to the user), NOT merely nag. FAIL-CLOSED: any inability to confirm under-budget → exhausted=True."""
    try:
        c = caps(conn, run_id)
        spend = checkpoint_ledger.get_budget(conn, run_id)          # HARNESS-fed totals: {files, actions, tokens}
        usd = usd_spent(spend["tokens"])
        elapsed = _elapsed_secs(conn, run_id, now)
        breaches: list[str] = []
        if spend["files"] >= c["files"]:
            breaches.append(f"files {spend['files']}/{int(c['files'])}")
        if spend["actions"] >= c["actions"]:
            breaches.append(f"actions {spend['actions']}/{int(c['actions'])}")
        if spend["tokens"] >= c["tokens"]:
            breaches.append(f"tokens {spend['tokens']}/{int(c['tokens'])}")
        if usd >= c["usd"]:
            breaches.append(f"${usd}/${c['usd']}")
        if elapsed is not None and elapsed >= c["wall_clock_secs"]:
            breaches.append(f"wall_clock {int(elapsed)}s/{int(c['wall_clock_secs'])}s")
        return {"exhausted": bool(breaches), "breaches": breaches,
                "spend": {**spend, "usd": usd, "elapsed_secs": elapsed}, "caps": c}
    except Exception as e:  # noqa: BLE001 — a breaker that can't confirm safety must TRIP
        return {"exhausted": True, "breaches": [f"budget check failed → fail-closed HALT: {e!r}"],
                "spend": {}, "caps": {}}


def charge(conn: sqlite3.Connection, run_id: str, files: int = 0, actions: int = 0, tokens: int = 0) -> dict[str, Any]:
    """Record real spend against a run (thin wrapper on the ledger) AND against the GLOBAL day ledger. The driver
    calls this with HARNESS-measured subagent token usage after each dispatch, then polls budget_exhausted /
    global_exhausted — so the meter is fed by the harness, not the builder's self-report. Returns the per-run check."""
    from ambient.store import global_budget
    checkpoint_ledger.bump(conn, run_id, files=files, actions=actions, tokens=tokens)
    global_budget.bump(conn, tokens=tokens)      # every token also counts against the whole-flower day ceiling
    return budget_exhausted(conn, run_id)


def record_bloom(conn: sqlite3.Connection, *, now: datetime | None = None) -> dict[str, Any]:
    """Count ONE bloom against the day's bloom-count ceiling. The flower MUST call this at every bloom-open, so
    GLOBAL_DAILY_BLOOMS_CAP bounds a runaway auto-bloomer INDEPENDENTLY of token cost (a near-zero-token but
    side-effecting bloom still counts). Returns the global check AFTER counting — the caller halts if exhausted."""
    from ambient.store import global_budget
    global_budget.bump(conn, blooms=1, now=now)
    return global_exhausted(conn, now=now)


def global_exhausted(conn: sqlite3.Connection, *, now: datetime | None = None) -> dict[str, Any]:
    """The WHOLE-FLOWER day ceiling: True the instant today's total tokens / dollars / bloom-count crosses the global
    cap, across every run. The flower's selector MUST poll this (in addition to the per-run breaker) and HALT on True —
    it is the only thing bounding fully-auto blooming. FAIL-CLOSED: any read error → exhausted=True."""
    try:
        from ambient.store import global_budget
        g = global_budget.get(conn, now=now)
        usd = usd_spent(g["tokens"])
        breaches = []
        if g["tokens"] >= GLOBAL_DAILY_TOKENS_CAP:
            breaches.append(f"day tokens {g['tokens']}/{GLOBAL_DAILY_TOKENS_CAP}")
        if usd >= GLOBAL_DAILY_USD_CAP:
            breaches.append(f"day ${usd}/${GLOBAL_DAILY_USD_CAP}")
        if g["blooms"] >= GLOBAL_DAILY_BLOOMS_CAP:
            breaches.append(f"day blooms {g['blooms']}/{GLOBAL_DAILY_BLOOMS_CAP}")
        return {"exhausted": bool(breaches), "breaches": breaches,
                "spend": {**g, "usd": usd},
                "caps": {"tokens": GLOBAL_DAILY_TOKENS_CAP, "usd": GLOBAL_DAILY_USD_CAP,
                         "blooms": GLOBAL_DAILY_BLOOMS_CAP}}
    except Exception as e:  # noqa: BLE001 — the global breaker must trip when it can't confirm the day is under budget
        return {"exhausted": True, "breaches": [f"global budget check failed → fail-closed HALT: {e!r}"],
                "spend": {}, "caps": {}}
