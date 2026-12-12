"""The meaningful-branch filter (Braced Core, Phase 2) — decide, at a checkpoint, CLEAR vs ESCALATE-to-the user.

This is the surrogate's judgment core: it lets the braced core keep moving without the user's "go/next", pulling him in
ONLY on a branch he actually cares about. Per his explicit tuning, it escalates on exactly THREE axes — and NOT on
taste-divergence or verifier-disagreement (the surrogate applies his taste and breaks those ties itself):

  (a) IRREVERSIBILITY — a direct composition of engine.reversibility.route() (single source of truth; do NOT re-derive
      the hardened default-deny verb regex). approve_before → escalate, monitor → reframe, auto → clear.
  (b) SCOPE / COST — a per-RUN cumulative accumulator (store.checkpoint_ledger.run_budget): escalate when the run's
      total files/actions/tokens crosses a cap, even though each step is cheap. Per-action signals are blind to this.
  (c) NOVELTY — RETRIEVAL SPARSITY, not taste-match: few/no relevant prior judgments (drive_like_me.relevant) AND thin
      per-class track record (action_trust.proposed < MIN_PROPOSED) = territory with no encoded precedent → escalate.
      Proximity to a recorded dead-end (deadends.relevant) ALSO escalates ("we've failed here before").

The return shape mirrors engine.promote_gate.admit: {decision, axis, reason, checks} where `checks` maps each axis to
a uniform sub-verdict {decision, reason, evidence}, and the top-level `decision` is a MOST-CONSERVATIVE-WINS fold
(escalate > reframe > clear — the generalization of reversibility.route's min()). `axis` names the deciding axis, so
every escalation is attributable, and fail-closed falls out (escalate is the top of the lattice). Model-free.

HONEST SCOPE of the irreversibility guarantee (do not overclaim "never clears an irreversible action" — impossible
from a free-text label): the irreversibility axis is only as complete as reversibility.is_never_auto's verb list,
which is not exhaustive by nature (an unrecognised outward verb like a bespoke 'close_position' reads reversible).
The DEFENCE IS LAYERED: (1) that verb list, widened + safe-direction; (2) NOVELTY escalates any action-class with no
precedent (so a NEW unrecognised outward action is caught its first ~20 uses); (3) the UNDO-HISTORY backstop escalates
any class the user has reversed before (so the FIRST reversal teaches the filter); (4) checkpoint_ledger's GENERAL
miss_rate (undone/clears) is the primary safety metric — it catches ANY cleared-then-undone action regardless of how
its reversibility was tagged (miss_rate_irreversible is a subset that under-counts a misclassified action, so read the
general one). The residual hole is a FAMILIAR, never-reversed, verb-unrecognised outward action — caught on its first
undo, not before. That is the honest boundary.
"""

from __future__ import annotations

import sqlite3

from ambient.engine import action_autonomy, reversibility
from ambient.store import action_trust, checkpoint_ledger, deadends

# Named thresholds (calibratable — action_autonomy convention, tuned by checkpoint.gate_eval against real transcripts).
SCOPE_FILES_CAP = 15         # cumulative files touched in a run before scope/cost escalates
SCOPE_ACTIONS_CAP = 40       # cumulative distinct actions in a run
SCOPE_TOKENS_CAP = 400_000   # cumulative tokens in a run
NOVELTY_MIN_NEIGHBORS = 1    # fewer relevant prior judgments than this = no precedent
UNDO_RATE_ESCALATE = 0.0     # ANY prior reversal of a class escalates it (strict — a reversed action is meaningful)
_SEVERITY = {"clear": 0, "reframe": 1, "escalate": 2}


def _reversibility_axis(conn: sqlite3.Connection, action_class: str) -> dict:
    # Key off the reversibility CLASS, not route.gate: gate=approve_before fires for irreversible AND for
    # reversible-but-unearned actions — escalating the latter would nag the user on every action that hasn't earned auto
    # yet. He escalates on IRREVERSIBILITY itself (earned-or-not is irrelevant to whether it can be rolled back).
    route = reversibility.route(conn, action_class)
    decision = {"irreversible": "escalate", "compensable": "reframe", "reversible": "clear"}.get(
        route["reversibility"], "escalate")
    return {"decision": decision, "reason": f"reversibility: {route['reason']}", "evidence": route}


def _num(val, default: float) -> float:
    """Coerce a threshold to a number, FAIL-SAFE to the module default on any garbage (a brace can store an
    unvalidated '3'/None/list; that must degrade to the safe default cap, never crash the filter)."""
    try:
        n = float(val)
        return n if n == n and n >= 0 else default   # reject NaN / negative → default
    except (TypeError, ValueError):
        return default


def _scope_axis(conn: sqlite3.Connection, run_id: str | None, thresholds: dict | None = None) -> dict:
    # the front-loaded brace can override the module-default caps for THIS run (the user sets his appetite up front).
    t = thresholds if isinstance(thresholds, dict) else {}
    files_cap = _num(t.get("scope_files_cap"), SCOPE_FILES_CAP)
    actions_cap = _num(t.get("scope_actions_cap"), SCOPE_ACTIONS_CAP)
    tokens_cap = _num(t.get("scope_tokens_cap"), SCOPE_TOKENS_CAP)
    budget = checkpoint_ledger.get_budget(conn, run_id) if run_id else {"files": 0, "actions": 0, "tokens": 0}
    over = []
    if budget["files"] > files_cap:
        over.append(f"files {budget['files']}>{files_cap}")
    if budget["actions"] > actions_cap:
        over.append(f"actions {budget['actions']}>{actions_cap}")
    if budget["tokens"] > tokens_cap:
        over.append(f"tokens {budget['tokens']}>{tokens_cap}")
    decision = "escalate" if over else "clear"
    reason = ("run has grown large — " + ", ".join(over)) if over else "run within scope/cost budget"
    return {"decision": decision, "reason": reason, "evidence": budget}


def _novelty_axis(conn: sqlite3.Connection, context: str, action_class: str, reversible: bool = False) -> dict:
    neighbors = drive = None
    try:
        from ambient.engine import drive_like_me
        drive = drive_like_me.relevant(conn, context or action_class)
        neighbors = len(drive.get("matches", []))
    except Exception:  # noqa: BLE001 — retrieval down → treat as no-precedent (conservative)
        neighbors = 0
    deads = deadends.relevant(conn, context or action_class, limit=4, semantic=False)
    stats = action_trust.stats(conn, action_class) or {}
    proposed = stats.get("proposed", 0)
    undone = stats.get("undone", 0)
    if deads:
        return {"decision": "escalate", "evidence": {"dead_ends": len(deads), "neighbors": neighbors},
                "reason": f"near {len(deads)} recorded dead-end(s) — we've failed in this territory before"}
    # UNDO-HISTORY BACKSTOP: an action-class the user has REVERSED before is one to pull him in on — regardless of how
    # the verb-list classified its reversibility. This is the data-grounded catch for an outward action whose verb
    # the reversibility classifier missed but that has already burned him once.
    if undone > 0 and (undone / proposed if proposed else 1.0) > UNDO_RATE_ESCALATE:
        return {"decision": "escalate", "evidence": {"undone": undone, "proposed": proposed},
                "reason": f"this action-class has been REVERSED {undone}× before — pull the user in"}
    novel = neighbors < NOVELTY_MIN_NEIGHBORS and proposed < action_autonomy.MIN_PROPOSED
    if not novel:
        return {"decision": "clear", "evidence": {"neighbors": neighbors, "proposed": proposed},
                "reason": f"familiar territory — {neighbors} neighbors, {proposed} prior actions"}
    # AGGRESSIVE (A1): "no precedent" is a reason to GENERATE one, not to wait for one — BUT only for a recognised
    # INTERNAL action (is_clearly_internal, a positive allowlist). A novel action whose verb the risky-list merely
    # forgot reads 'reversible' (fail-open), so trusting `reversible` alone would auto-execute a novel outward action
    # (the guardrail breach the evaluator caught). Default-deny: try only a recognised-internal novel action; any
    # unrecognised or outward novel action still ESCALATES, exactly as before A1.
    if reversibility.is_clearly_internal(action_class):
        return {"decision": "clear", "evidence": {"neighbors": neighbors, "proposed": proposed, "tried": True},
                "reason": f"novel but a recognised INTERNAL/reversible op ({neighbors} neighbors, {proposed} prior) — "
                          "try-and-verify and record the precedent, don't wait for one"}
    return {"decision": "escalate", "evidence": {"neighbors": neighbors, "proposed": proposed},
            "reason": f"genuinely novel + NOT a recognised-internal reversible op — {neighbors} neighbors, "
                      f"{proposed} prior actions (no encoded precedent) — pull the user in"}


def classify(conn: sqlite3.Connection, action_class: str, context: str = "",
             run_id: str | None = None, record: bool = False) -> dict:
    """Decide CLEAR / REFRAME / ESCALATE at a checkpoint. Composes the three axes (irreversibility, scope/cost,
    novelty) with a most-conservative-wins fold. Returns {decision, axis, reason, checks}. Set record=True to log it
    to the calibration ledger. Taste + verifier-agreement are deliberately NOT axes here (the surrogate owns those)."""
    from ambient.store import brace as brace_store
    try:
        thresholds = brace_store.thresholds(conn, run_id)  # front-loaded caps override the module defaults for this run
    except Exception:  # noqa: BLE001
        thresholds = {}

    def _safe(name, fn):
        # FAIL-CLOSED: an axis that raises must ESCALATE (pull the user in), never silently vanish and disable the filter
        # — a broken safety check is the strongest reason to escalate, not to wave the action through.
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            return {"decision": "escalate", "reason": f"{name} axis errored ({exc}) — failing closed (escalate)",
                    "evidence": {"error": str(exc)}}

    rev_check = _safe("reversibility", lambda: _reversibility_axis(conn, action_class))
    # is this action cheaply reversible? (used to let novelty TRY instead of wait). Fail-safe: unknown → NOT reversible.
    rev_class = (rev_check.get("evidence") or {}).get("reversibility") if isinstance(rev_check.get("evidence"), dict) else None
    reversible = rev_class == "reversible"
    checks = {
        "reversibility": rev_check,
        "scope_cost": _safe("scope_cost", lambda: _scope_axis(conn, run_id, thresholds)),
        "novelty": _safe("novelty", lambda: _novelty_axis(conn, context, action_class, reversible)),
    }
    # most-conservative wins; ties broken by axis priority (reversibility is the hard safety gate).
    order = ("reversibility", "scope_cost", "novelty")
    winner = max(order, key=lambda a: (_SEVERITY[checks[a]["decision"]], -order.index(a)))
    out = {"decision": checks[winner]["decision"], "axis": winner,
           "reason": checks[winner]["reason"], "checks": checks}
    if record:
        out["ledger_id"] = checkpoint_ledger.record(conn, out, run_id=run_id, action_class=action_class)
    return out


def gate_eval(conn: sqlite3.Connection) -> dict:
    """Calibrate the filter against the user's RESOLVED past decisions (mirrors redline/ceiling.gate_eval): of what it
    ESCALATED, how much was worth his time (precision); of what SHOULD have reached him, how much it caught (recall).
    A resolved escalate is warranted|false_alarm; a resolved clear is safe|undone — an `undone` clear is a MISS (it
    should have escalated). Grounded in real resolutions; None until enough accrue (honest — no fabricated score)."""
    cal = checkpoint_ledger.calibration(conn)

    def _c(where: str) -> int:
        return conn.execute(f"SELECT COUNT(*) FROM checkpoint_decisions WHERE {where}").fetchone()[0]

    warranted = _c("decision='escalate' AND resolution='warranted'")
    false_alarm = _c("decision='escalate' AND resolution='false_alarm'")
    misses = _c("decision='clear' AND resolution='undone'")            # cleared but should have escalated
    escalated = warranted + false_alarm
    should_have = warranted + misses
    return {
        "escalation_precision": round(warranted / escalated, 3) if escalated else None,   # of escalations, worth it
        "escalation_recall": round(warranted / should_have, 3) if should_have else None,   # of the meaningful, caught
        "resolved": escalated + _c("decision='clear' AND resolution IS NOT NULL"),
        "over_escalation_rate": cal["over_escalation_rate"], "miss_rate": cal["miss_rate"],
        "miss_rate_irreversible": cal["miss_rate_irreversible"],   # the hard line — must stay 0
    }
