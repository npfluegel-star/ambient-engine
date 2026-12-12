"""Hermes dispatcher — routes Ambient catches to Hermes kanban tasks for execution.

The Ambient twin proposes (via catches); Hermes orchestrates the execution;
Claude Code acts. This module is the handoff seam.

Hooked into the brain loop (__main__.py) with a timer; gated by Settings.hermes_dispatch.
Also callable from CLI: `ambient hermes-dispatch` / `ambient hermes-dispatch --dry-run`.
"""

from __future__ import annotations

import json
import sys
from typing import Any

import sqlite3

from ambient.hermes import client as hermes_client
from ambient.store import catches as catches_store
from ambient.store import entities as entities_store


# Trigger types worth handing to an autonomous worker (the rest are nudges
# that don't need execution — briefings, scorecards, etc.).
DISPATCHABLE_TRIGGERS = frozenset({
    "meeting_prep",         # prep before a real meeting
    "follow_up",            # draft the owed follow-up (deal or person)
    "relationship_drift",   # draft a re-engage note
    "owed_reply",           # draft the owed reply
    "decision_review",      # fetch + record a past deal call's outcome
})


def _body_for(catch: dict[str, Any], entity_name: str | None) -> str:
    trigger = catch.get("trigger", "")
    headline = catch.get("headline", trigger)
    rationale = catch.get("rationale", "")
    suggested = catch.get("suggested_prompt", "")

    lines = [
        f"[Ambient] {trigger}",
        f"",
        f"Headline: {headline}",
    ]
    if entity_name:
        lines.append(f"Entity: {entity_name}")
    if rationale:
        lines.append(f"Rationale: {rationale}")
    if suggested:
        lines.append(f"Suggested action: {suggested}")

    return "\n".join(lines)


# Statuses a dispatch sweep will pick up: fresh 'new' catches plus any that a
# previously DEGRADED hermes failed on (P3a). Retrying dispatch_failed lets a
# recovered hermes pick the work back up; the circuit breaker bounds retries so
# a permanently-broken hermes still trips instead of looping forever.
DISPATCH_STATUSES = ("new", "dispatch_failed")


def _list_new_catches(conn: sqlite3.Connection, limit: int,
                      statuses: tuple[str, ...] = ("new",)) -> list[dict[str, Any]]:
    """Fetch dispatchable catches, ordered by relevance then created_at."""
    rows: list[sqlite3.Row] = []
    for status in statuses:
        rows += catches_store.list_by_status(conn, status, limit=limit)
    result = []
    for r in rows:
        try:
            payload = json.loads(r["payload"]) if r["payload"] else {}
        except (json.JSONDecodeError, TypeError):
            payload = {}
        row_dict = dict(r)
        row_dict["headline"] = row_dict.get("headline") or payload.get("headline", "")
        row_dict["rationale"] = row_dict.get("rationale") or payload.get("rationale", "")
        row_dict["suggested_prompt"] = (
            row_dict.get("suggested_prompt") or payload.get("suggested_prompt", "")
        )
        row_dict["entity_name"] = (
            entities_store.canonical_for(conn, row_dict["entity_id"])
            if row_dict.get("entity_id")
            else None
        )
        result.append(row_dict)
    return result


# --- Circuit-breaker health surface (P3c) -----------------------------------
# When the breaker trips, dispatch silently flips to disabled. Write a status
# file the menubar / surface API can read so the user is TOLD, instead of
# believing dispatch is still on.

def _breaker_path():
    from ambient.config import paths
    return paths().data_dir / "hermes_breaker_tripped.json"


def record_breaker_trip(reason: str) -> None:
    """Persist a breaker-trip marker (timestamp + reason) for the surface layer."""
    from datetime import datetime, timezone

    payload = {
        "tripped": True,
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "reason": reason,
    }
    try:
        p = _breaker_path()
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2))
        tmp.replace(p)  # atomic
    except OSError as exc:
        print(f"hermes: failed to write breaker status: {exc}", file=sys.stderr)


def clear_breaker_trip() -> None:
    """Clear the breaker marker after a fully-clean sweep (dispatch is healthy)."""
    try:
        _breaker_path().unlink(missing_ok=True)
    except OSError:
        pass


def breaker_status() -> dict:
    """Read the breaker marker for the surface API. {'tripped': False} if healthy."""
    try:
        data = json.loads(_breaker_path().read_text())
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError):
        return {"tripped": False}
    # The file parsed but may be a valid-JSON non-object (null / list / number if
    # something other than record_breaker_trip wrote it). /hermes-health is typed
    # dict and the menubar indexes ['tripped'] — coerce anything non-dict to the
    # healthy default rather than leak a null/list through the endpoint.
    if not isinstance(data, dict):
        return {"tripped": False}
    return data


def dry_run(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    return [
        {
            "catch_id": c["catch_id"],
            "trigger": c["trigger"],
            "headline": c.get("headline"),
            "entity": c.get("entity_name"),
        }
        for c in _list_new_catches(conn, limit)
        if c["trigger"] in DISPATCHABLE_TRIGGERS
    ]


def _record_orphan(conn: sqlite3.Connection, catch_id: str, task_id: Any) -> None:
    """FP1: durably record an orphaned dispatch. The catch row is GONE (so an
    UPDATE against it writes 0 rows — the old 'orphaned' set_status was dead
    code), yet the kanban task exists with no Ambient record. Write the orphan
    to mcp_audit, which survives the missing row and is queryable via
    `ambient audit`, so the dangling task is auditable rather than invisible."""
    try:
        conn.execute(
            "INSERT INTO mcp_audit (tool, summary) VALUES (?, ?)",
            ("hermes_orphan",
             f"catch {catch_id} vanished before dispatch was recorded; "
             f"kanban task {task_id} is orphaned"),
        )
    except sqlite3.Error as exc:  # never let audit-logging break dispatch
        print(f"hermes: failed to record orphan for {catch_id}: {exc}",
              file=sys.stderr)


def dispatch_pending(conn: sqlite3.Connection, limit: int = 10) -> list[dict]:
    """Pick up dispatchable catches, create kanban tasks, mark dispatched.

    Success -> status 'dispatched'. Failure -> status 'dispatch_failed' (P3a) so
    the catch is NOT left 'new' to be silently expired to 'ignored' at 6h (which
    poisoned the precision flywheel with a false user-ignored signal)."""
    results = []
    for catch in _list_new_catches(conn, limit * 3, statuses=DISPATCH_STATUSES):
        if catch["trigger"] not in DISPATCHABLE_TRIGGERS:
            continue

        body = _body_for(catch, catch.get("entity_name"))
        title = f"[Ambient] {catch.get('headline', catch['trigger'])}"

        res = hermes_client.kanban_create(
            title=title,
            body=body,
            # Route to the locked-down ambient-worker profile, land PARKED
            # ('blocked') for review, and time-box the worker (P0). Nothing runs
            # until the user promotes the card off the blocked column.
            assignee="ambient-worker",
            workspace="scratch",
            initial_status="blocked",
            max_runtime="5m",
            idempotency_key=f"ambient-{catch['catch_id']}",
            max_retries=2,
        )

        orphaned = False
        if res["ok"]:
            # FP3: don't ignore set_status's bool. A False return means the catch
            # row is gone (retention purge, learn.expire_catches, manual wipe) —
            # the kanban task now exists with no Ambient record. Record the orphan
            # somewhere durable (FP1) instead of writing 'orphaned' to the missing
            # row (a no-op) and claiming false auditability.
            if not catches_store.set_status(conn, catch["catch_id"], "dispatched"):
                orphaned = True
                _record_orphan(conn, catch["catch_id"], res["task_id"])
                print(
                    f"hermes: catch {catch['catch_id']} vanished before dispatch "
                    f"could be recorded — kanban task {res['task_id']} is orphaned",
                    file=sys.stderr,
                )
        else:
            # P3a: mark the failed catch so it isn't expired to 'ignored' and
            # doesn't poison precision; a recovered hermes retries it next sweep.
            catches_store.set_status(conn, catch["catch_id"], "dispatch_failed")

        results.append({
            "catch_id": catch["catch_id"],
            "trigger": catch["trigger"],
            "ok": res["ok"],
            "task_id": res["task_id"],
            "error": res["error"],
            "orphaned": orphaned,
        })

        if len(results) >= limit:
            break

    return results


# --- Loop-state helpers (pure; unit-tested in test_hermes_dispatcher) --------
# These encode the brain-loop timing/breaker logic that used to live inline in
# __main__ untested (FP2 enable-edge flush, FP4 partial-success breaker reset).

def rearm_next_hermes(now: float, next_hermes: float, *, was_enabled: bool,
                      enabled: bool, prev_interval: int, interval: int,
                      was_paused: bool = False, paused: bool = False) -> float:
    """Deadline for the next dispatch sweep.

    Dispatch is ACTIVE only when enabled AND not paused. We re-arm one FULL
    interval out on the inactive->active edge so the whole backlog is NOT flushed
    instantly with no review window. That edge covers three transitions:

    P2: the False->True enable edge (the normal `--hermes-on` toggle while the
    loop is already running).
    FP6: the pause->resume edge. A pause longer than one interval lets
    `next_hermes` fall into the past (the dispatch block is skipped while paused,
    so the deadline is never reset); without treating resume as an active edge the
    backlog would dump the instant capture resumes — the FP2 flush by another door.
    P1: if the interval changed while active, re-arm relative to `now` rather than
    reusing a stale (possibly past) deadline.

    Otherwise leave `next_hermes` untouched — re-computing it every reload would
    push the deadline forward forever and dispatch would never fire."""
    active = enabled and not paused
    was_active = was_enabled and not was_paused
    if active and not was_active:
        return now + interval
    if active and interval != prev_interval:
        return now + interval
    return next_hermes


def count_failures(failures: int, dispatched: list[dict]) -> int:
    """FP4: per-catch failure counting for the circuit breaker.

    Reset ONLY on a fully-clean sweep (>=1 candidate, all ok) — a single success
    amid failures no longer masks a DEGRADED hermes. Increment by the number of
    failed candidates. An empty sweep (no candidates) leaves the counter as-is
    (an idle queue is neither health nor failure)."""
    if not dispatched:
        return failures
    failed = [d for d in dispatched if not d.get("ok")]
    if failed:
        return failures + len(failed)
    return 0
