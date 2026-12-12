"""Quantified autonomy verdict (Deeper Dream, Pillar 6) — may an action-class AUTO-execute, or only propose?

Doneyli's numeric protocol, per action-class: auto-execute is earned only when the class's own track record
clears EVERY threshold — enough reviewed proposals, a high accept-as-is rate, rare + small edits, high
confidence, near-zero undo — AND the class is not on the hard NEVER-auto list (irreversible / outward-facing
actions never auto, regardless of the numbers). Reversible: an undo pushes the class back below threshold.

Grounds the existing global autonomy ladder in per-action-class NUMBERS instead of one blended rung. Model-free.
"""

from __future__ import annotations

import re
import sqlite3

from ambient.store import action_trust

# hard NEVER-auto — irreversible or outward-facing; these can only ever PROPOSE, no matter the stats.
NEVER_AUTO = {"push", "send_email", "send_message", "external_call", "delete", "deploy", "publish",
              "merge_to_main", "spend", "post_public"}
# DEFAULT-DENY by VERB: action_class is free text, so an exact allowlist is bypassed by a synonym
# ("git_push", "rm", "wire_transfer", "deployment"). Match any irreversible/outward VERB in the label instead —
# a benign class that happens to match just stays at "propose" (the safe direction).
# SAFETY DIRECTION: a false positive only over-cautiously forces 'propose' (free); a false NEGATIVE lets an
# outward action auto-execute (critical). So dangerous stems match as SUBSTRINGS — 'pay' catches repay/prepay/
# payment, 'post' catches repost — NOT with \b/lookaround boundaries, which a letter prefix like 're' defeats
# ('repay' slipped straight to auto before this). Only genuinely-ambiguous SHORT tokens (rm/api/dns) keep a
# boundary, and it's LETTER-only with '_' as a separator so 'git_rm' still matches (\b treats '_' as a word char).
_RISKY_VERB = re.compile(
    r"push|send|email|mail|deliver|delet|remov|drop|deploy|publish|post|merge|spend|transfer|"
    r"pay|purchase|charg|refund|exec|external|wire|tweet|commit|release|revoke|grant|migrat|"
    r"broadcast|notify|alert|share|invite|subscrib|"
    # high-stakes outward/irreversible verbs, chosen low-false-positive (stems rare in benign labels). This list is
    # NOT exhaustive by nature (e.g. 'close'/'export' are omitted — too ambiguous to add without over-escalating
    # close_file/export_json). The aggressive relaxations do NOT rely on this being complete: they gate on the
    # POSITIVE reversibility.is_clearly_internal allowlist instead, so an unrecognised verb stays conservative.
    r"terminat|liquidat|authoriz|cancel|settle|submit|suspend|withdraw|payout|remit|disburse|escrow|"
    r"(?<![a-z])sms(?![a-z])|(?<![a-z])dm(?![a-z])|"
    r"(?<![a-z])rm(?![a-z])|(?<![a-z])api(?![a-z])|(?<![a-z])dns(?![a-z])", re.I)


def is_never_auto(action_class: str) -> bool:
    """True if the class is on the explicit NEVER list OR its label contains an irreversible/outward verb
    (default-deny — a free-text synonym must not slip past the safety gate)."""
    c = (action_class or "").strip().lower()
    return c in NEVER_AUTO or bool(_RISKY_VERB.search(c))

MIN_PROPOSED = 20        # thin data → propose (mirrors autonomy.MIN_RESOLVED)
MIN_ACCEPT_RATE = 0.90   # (approved + edited) / proposed
MAX_EDIT_RATE = 0.20     # edited / accepted — edits should be rare
MAX_AVG_EDIT = 0.10      # average edit distance (0..1) among edited — edits should be small
MIN_AVG_CONF = 0.85
MAX_UNDO_RATE = 0.05     # a single reversal is very costly to trust


def metrics_clear(conn: sqlite3.Connection, action_class: str) -> dict:
    """The NUMERIC track-record gate ALONE (no NEVER-auto veto): return {cleared: bool, reason, metrics}. This is
    the earned-trust signal shared by the plain autonomy verdict AND the reversibility router's COMPENSABLE tier
    (where the outward-verb veto is deliberately relaxed by a verified undo + human-on-the-loop)."""
    s = action_trust.stats(conn, action_class)
    proposed = (s or {}).get("proposed", 0)
    if not s or proposed < MIN_PROPOSED:
        return {"cleared": False, "reason": f"thin data ({proposed}/{MIN_PROPOSED} reviewed proposals)"}

    # NET accepts: an undo REVERSES an accept, so it can't leave accept_rate inflated at 1.0.
    net_accepts = max(0, s["approved"] + s["edited"] - s["undone"])
    accepts = s["approved"] + s["edited"]
    metrics = {
        "accept_rate": round(net_accepts / proposed, 3),
        "edit_rate": round(s["edited"] / accepts, 3) if accepts else 1.0,
        "avg_edit_distance": round(s["sum_edit_distance"] / s["n_edit"], 3) if s["n_edit"] else 0.0,
        "avg_confidence": round(s["sum_confidence"] / s["n_confidence"], 3) if s["n_confidence"] else 0.0,
        "undo_rate": round(s["undone"] / proposed, 3),
    }
    checks = {
        "accept_rate": metrics["accept_rate"] >= MIN_ACCEPT_RATE,
        "edit_rate": metrics["edit_rate"] <= MAX_EDIT_RATE,
        "avg_edit_distance": metrics["avg_edit_distance"] <= MAX_AVG_EDIT,
        "avg_confidence": metrics["avg_confidence"] >= MIN_AVG_CONF,
        "undo_rate": metrics["undo_rate"] < MAX_UNDO_RATE,   # STRICT: even a boundary undo-rate blocks auto
    }
    if all(checks.values()):
        return {"cleared": True, "reason": "all thresholds cleared", "metrics": metrics}
    blockers = [k for k, ok in checks.items() if not ok]
    return {"cleared": False, "reason": "below threshold on: " + ", ".join(blockers), "metrics": metrics}


def action_autonomy(conn: sqlite3.Connection, action_class: str) -> dict:
    """Return {level: 'propose'|'auto', reason, metrics}. 'auto' only when every threshold clears and the class
    is not NEVER-auto; else 'propose' naming the blocker(s). Never grants autonomy on thin data or an undo history."""
    if is_never_auto(action_class):
        return {"level": "propose", "action_class": action_class,
                "reason": f"'{action_class}' is NEVER-auto (irreversible / outward-facing verb)"}
    g = metrics_clear(conn, action_class)
    level = "auto" if g["cleared"] else "propose"
    out = {"level": level, "action_class": action_class, "reason": g["reason"]}
    if "metrics" in g:
        out["metrics"] = g["metrics"]
    return out
