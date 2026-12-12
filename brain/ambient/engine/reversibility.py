"""Reversibility router (Deeper Dream, Pillar 5) — autonomy rises exactly as fast as ROLLBACK is provable.

The safe path from human-IN-the-loop to human-ON-the-loop isn't fewer tripwires — it's coupling autonomy to
REVERSIBILITY. An action may auto-execute only if it can be cleanly rolled back; an irreversible/outward action
(push, send, delete, deploy) ALWAYS requires approval-before, no matter how spotless its track record. This is
how the system runs itself more without losing control: the ceiling on autonomy is set by provable rollback,
not by trust alone. ("Human above the loop" — a named accountability owner — remains, separate from the gate.)

The router classifies an action's reversibility and returns the oversight gate = min(earned autonomy from the
Stage-4 quantified ladder, what rollback permits). Model-free; composes engine.action_autonomy.
"""

from __future__ import annotations

import re
import sqlite3
import time

from ambient.engine import action_autonomy as aa
from ambient.store import rate_limit, saga

REVERSIBLE = "reversible"        # internal, undo-logged (Ambient autonomy_undo) — safe to auto if EARNED
COMPENSABLE = "compensable"      # effectful but a VERIFIED compensating undo exists — human-ON, not a perfect rollback
IRREVERSIBLE = "irreversible"    # no rollback a compensator can rescue — push/send/wire/deploy/external

_LAW = "autonomy rises exactly as fast as rollback is provable"

# VELOCITY CAP on the one executable outward path (the 'monitor' gate). Every other gate in this router is
# STATIC: a class that is compensable + actuator-allowlisted + metrics-earned stays granted forever, so a
# runaway loop can fire the same real outward effect a thousand times having passed every check exactly
# once. Rollback provability is per-action; it says nothing about RATE. Human-ON-the-loop is only
# meaningful at a rate a human can actually watch, so the grant is additionally capped per class per
# window (store/rate_limit.py — fail-closed against backwards clocks and TOCTOU). At/over cap the gate
# degrades to approve_before (human-IN), never to a silent allow.
OUTWARD_CAP = 5
OUTWARD_WINDOW_SECONDS = 3600.0

# FAIL-CLOSED (default-deny): do NOT enumerate the dangerous verbs (that's fail-open — any verb you forget, or
# any affixed form like 'repay', slips straight through, which is exactly the bug the evaluator caught). Instead,
# EVERY outward/effectful action (is_never_auto) is IRREVERSIBLE by default; only a SHORT allowlist of genuinely
# recoverable verbs can even be considered for the COMPENSABLE tier, and only then with a VERIFIED undo. A verb
# not on this list stays approval-before forever — a self-registered "compensator" can never bypass the core.
# (Short/ambiguous tokens keep a LETTER-only boundary so '_' counts as a separator: 'git_rm' matches, 'confirm'
# does not.)
_COMPENSABLE_VERBS = re.compile(
    r"delet|remov|archiv|renam|relabel|unpublish|disable|deactivat|revoke|grant|migrat|restore|"
    r"(?<![a-z])rm(?![a-z])|(?<![a-z])drop(?![a-z])|(?<![a-z])move(?![a-z])|(?<![a-z])merge(?![a-z])|"
    r"(?<![a-z])commit(?![a-z])|(?<![a-z])label(?![a-z])|(?<![a-z])tag(?![a-z])|(?<![a-z])draft(?![a-z])", re.I)

# POSITIVE allowlist of clearly-INTERNAL, reversible build verbs — used to gate the AGGRESSIVE relaxations
# (try-on-novelty in checkpoint, fast-lane verify in cascade). This is DEFAULT-DENY the safe way: an aggressive
# relaxation fires ONLY for a recognised-internal action; anything unrecognised stays conservative. Crucially this is
# NOT the inverse of is_never_auto — an unknown outward verb ('export_customer_data', 'close_position') is
# is_never_auto=False (fail-OPEN, reads 'reversible') but is_clearly_internal=False (fail-CLOSED, no relaxation). That
# closes the exact hole where a novel verb-missed outward action would otherwise be 'tried' or fast-laned.
_INTERNAL_VERB = re.compile(
    r"edit|refactor|renam|reorder|\badd\b|implement|writ|comput|analy|rank|prioriti|generat|pars|"
    r"transform|format|\bfix\b|updat|creat|extract|summari|classif|scor|\bplan\b|design|review|"
    r"annotat|sort|filter|dedup|normaliz|validat|lint|compil|render|cache|\bindex\b|calcul|derive|"
    r"restructur|clean|simplif|document|comment|typecheck|benchmark|profil", re.I)


# An OUTWARD HINT anywhere in the label disqualifies it — this closes the COMPOSITIONAL hole the evaluator found:
# 'format_export_customer_data' matches an internal verb ('format') but is really an outward export. is_never_auto's
# verb list is intentionally incomplete, so a COMPOUND label needs a second, broader outward screen. Deliberately
# broad (some ambiguous stems like close/open/record/order): for the AGGRESSIVE relaxations, over-denying is FREE
# (the action just takes the normal safe path) while a false negative would breach the guardrail. Not exhaustive —
# but combined with the positive internal-verb requirement it makes a compound-outward label default-deny.
_OUTWARD_HINT = re.compile(
    r"export|import|upload|download|publish|deploy|send|email|mail|notif|broadcast|(?<![a-z])sync(?![a-z])|backup|"
    r"restore|migrat|purge|archiv|truncat|(?<![a-z])drop(?![a-z])|charg|bill|invoic|payment|payout|refund|transfer|"
    r"wire|customer|client|vendor|patient|ledger|transaction|(?<![a-z])order(?![a-z])|ship|external|remote|"
    r"production|payroll|fund|withdraw|remit|settle|disburse|webhook|endpoint|(?<![a-z])close(?![a-z])|position|"
    r"account|(?<![a-z])record(?![a-z])|(?<![a-z])open(?![a-z])|delete|remov|revoke|grant|"
    # financial/legal/regulatory objects (audit breach #3: compound labels like 'format_stock_certificate' /
    # 'generate_regulatory_filing' / 'extract_bank_statement' / 'compile_board_resolution' carried an internal verb
    # but an outward object). Chosen to avoid code-common tokens (no bare 'statement'/'return'/'file'/'register'):
    r"certificate|regulat|complian|(?<![a-z])tax(?![a-z])|(?<![a-z])bank(?![a-z])|(?<![a-z])court(?![a-z])|legal|"
    r"filing|lodge|resolution|contract|binding|agreement|licen[sc]e|permit|disclos|notariz|remittance|settlement",
    re.I)


def is_clearly_internal(action_class: str) -> bool:
    """True only if the action's verb is a RECOGNISED internal, reversible build operation (edit/refactor/compute/...)
    AND the label carries NO outward hint anywhere. Gates the aggressive relaxations default-deny: an unrecognised or
    even faintly-outward label → False → stays on the normal safe path. (A COMPOUND like 'format_export_customer_data'
    is rejected by the outward screen even though it contains the internal verb 'format'.)

    HONEST LIMIT: this is a heuristic FLOOR that reduces risk, NOT a guarantee. Classifying safety from a free-text
    label is fundamentally incomplete (the outward screen is a denylist; a novel outward noun it doesn't list can
    still read as internal). It is safe to use as a gate on the AGGRESSIVE RELAXATIONS (a false positive there only
    grants a fast-lane/speculation on reversible internal work). It must NOT be the sole authority for wiring a real
    OUTWARD ACTUATOR to auto-execute — that requires an explicit allowlist of the specific permitted action classes
    plus the human gate, never this label heuristic alone."""
    c = (action_class or "").strip().lower()
    if aa.is_never_auto(c):                 # any outward/risky verb always beats the internal allowlist
        return False
    if _OUTWARD_HINT.search(c):             # a compound-outward label (internal verb + outward object) → not internal
        return False
    return bool(_INTERNAL_VERB.search(c))


def reversibility(conn: sqlite3.Connection, action_class: str) -> str:
    """Classify an action-class by how provably it can be rolled back.
      - outward/effectful (is_never_auto) AND on the recoverable allowlist AND has a VERIFIED compensating undo
        (saga) → COMPENSABLE (human-ON-the-loop).
      - any other outward/effectful action → IRREVERSIBLE (default-deny: no rollback we can confirm).
      - purely internal action → REVERSIBLE (the brain undo-logs it)."""
    if aa.is_never_auto(action_class):
        if _COMPENSABLE_VERBS.search(action_class or "") and saga.has_verified_compensator(conn, action_class):
            return COMPENSABLE
        return IRREVERSIBLE
    return REVERSIBLE


def _velocity_ok(conn: sqlite3.Connection, action_class: str, consume: bool,
                 cap: int = OUTWARD_CAP, window: float = OUTWARD_WINDOW_SECONDS) -> bool:
    """Is this outward class still inside its per-window velocity budget?

    `consume=True` means the caller is ABOUT TO FIRE the effect: use rate_limit.allow(), which does the
    check and the record atomically in one write-locked transaction, so two concurrent callers cannot
    both be granted the last slot. `consume=False` (the default — introspection, e.g. the
    reversibility_route MCP tool, or checkpoint/selfrewrite composing this router) must NOT spend
    budget, so it reads the count instead. Both directions fail CLOSED: rate_limit returns 0/False on
    any bad input or DB error, and a 0 count with a positive cap is the only thing that grants."""
    if consume:
        return rate_limit.allow(conn, action_class, time.time(), cap, window)
    return rate_limit.count_in_window(conn, action_class, time.time(), window) < cap


def route(conn: sqlite3.Connection, action_class: str, consume: bool = False) -> dict:
    """Oversight gate for an action = min(earned autonomy, what reversibility permits, remaining outward
    VELOCITY budget). Returns {reversibility, gate, reason, law, autonomy}. gate ∈ approve_before
    (human-IN) | monitor (human-ON) | auto.

    Pass `consume=True` only when the caller is actually about to FIRE the action — that atomically
    spends one slot of the outward velocity budget (see _velocity_ok). The default is read-only, so
    routing/introspection never burns budget."""
    rev = reversibility(conn, action_class)
    if rev == IRREVERSIBLE:
        return {"reversibility": rev, "gate": "approve_before", "law": _LAW,
                "reason": "irreversible/outward — rollback is not provable, so human approval is required "
                          "regardless of track record"}
    if rev == REVERSIBLE:
        verdict = aa.action_autonomy(conn, action_class)      # Stage-4 quantified ladder (incl. NEVER-auto veto)
        if verdict["level"] == "auto":
            # DEFAULT-DENY FLOOR (audit breach #1): REVERSIBLE here can be a FALSE NEGATIVE of the is_never_auto()
            # denylist — an unrecognized outward label (close_position, export_customer_data, record_transaction)
            # that merely dodged the risky-verb list falls through to REVERSIBLE, then earns 'auto' once a track
            # record accrues. Never grant UNSUPERVISED execution on a denylist miss: require the label be POSITIVELY
            # recognized as internal. An earned-but-unrecognized label caps at approve_before (human-in-the-loop).
            if is_clearly_internal(action_class):
                return {"reversibility": rev, "gate": "auto", "law": _LAW, "autonomy": verdict,
                        "reason": "reversible + earned + recognized-internal (clean undo) — safe to auto-execute"}
            return {"reversibility": rev, "gate": "approve_before", "law": _LAW, "autonomy": verdict,
                    "reason": "earned, but not POSITIVELY recognized as internal (only dodged the risky-verb "
                              "denylist) — default-deny to human approval; rollback is not provable"}
        return {"reversibility": rev, "gate": "approve_before", "law": _LAW, "autonomy": verdict,
                "reason": f"not yet earned — {verdict['reason']}"}
    # COMPENSABLE: the class IS an outward/effectful verb (action_autonomy would veto it to 'propose'), but a
    # VERIFIED compensating undo is registered — so the numeric track record ALONE earns human-ON-the-loop.
    # ACTUATOR ALLOWLIST (audit fix): 'monitor' means we actually FIRE the outward effect (human-on, not human-in).
    # That is the one executable outward path, so it is default-DENY: the class must be on the human-curated actuator
    # allowlist. A verified compensator + clean metrics is NOT enough — the user must have explicitly permitted this exact
    # class to auto-fire. Unlisted (the default, empty list) → approve_before, no matter how spotless the record.
    from ambient.store import actuator
    if not actuator.is_allowed(conn, action_class):
        return {"reversibility": rev, "gate": "approve_before", "law": _LAW,
                "reason": "compensable, but this outward class is NOT on the human-curated actuator allowlist — "
                          "default-deny; a real effect requires explicit human permission (allow_actuator), not just "
                          "an earned track record"}
    gate = aa.metrics_clear(conn, action_class)
    if gate["cleared"]:
        # VELOCITY CAP — the last check before the one path that fires a real outward effect. Every gate
        # above is static and stays satisfied forever; this one is the only thing that stops a runaway
        # loop from firing an earned, allowlisted outward class at machine speed. Fail-closed.
        if not _velocity_ok(conn, action_class, consume):
            return {"reversibility": rev, "gate": "approve_before", "law": _LAW, "autonomy": gate,
                    "reason": f"compensable + allowlisted + earned, but this outward class has hit its velocity "
                              f"cap ({OUTWARD_CAP} per {int(OUTWARD_WINDOW_SECONDS)}s) — human-ON-the-loop is only "
                              f"meaningful at a rate a human can watch, so further firing needs approval"}
        return {"reversibility": rev, "gate": "monitor", "law": _LAW, "autonomy": gate,
                "reason": "compensable (verified undo registered) + actuator-allowlisted + track record earned — run "
                          "human-ON-the-loop, monitor with the compensating undo staged"}
    return {"reversibility": rev, "gate": "approve_before", "law": _LAW, "autonomy": gate,
            "reason": f"compensable but not yet earned — {gate['reason']}"}
