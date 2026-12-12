"""Verifier agreement + escalation (Deeper Dream, Pillar 3) — surface DISAGREEMENT among no-oracle verifiers
so a split taste-verdict routes to a STRONGER check, instead of trusting one reviewer's confidence.

HONEST SCOPE — read this before using it. The original idea here was Bayesian Truth Serum (score verifiers on
being "surprisingly common"). It does NOT work for this job, and an earlier version of this file shipped the
flaw: with uninformative predictions (the honest default when a verifier has no model of its peers) the BTS
information score algebraically COLLAPSES TO MAJORITY VOTE, which would flag a lone CORRECT dissenter as a
"contrarian" and bless a wrong majority — the worst possible failure for a no-oracle honesty signal. More
deeply: NO oracle-free method can distinguish a correct minority from a contrarian (a lone right verdict is
mathematically identical to a lone wrong one without ground truth).

So this module makes the honest, narrow claim it CAN support: it measures agreement and says "the verifiers
disagree → ESCALATE to a real check." It does NOT judge which verifier is right/honest, assigns NO blame to
the minority, and NEVER overrides an oracle. For this whole system, "escalate" means route to a machine oracle
(Stages 1–2 — keel-equiv / grounded checks), not to a vote. Disagreement is a low-confidence flag, not a verdict.
"""

from __future__ import annotations


def agreement(verdicts: list[str], split_threshold: float = 1.0) -> dict:
    """verdicts = ["pass"|"fail", ...] from k>=2 INDEPENDENT verifiers on a no-oracle (taste/design) call.
    Returns the majority call, the agreement fraction, and escalate=True on a split (< threshold agreement) —
    a signal to route to a stronger/oracle check, NOT a resolution. Never flags a verifier as wrong: the
    minority may be the correct one. Empty/1-verifier input → escalate (can't corroborate)."""
    k = len(verdicts)
    if k < 2:
        return {"n": k, "majority": (verdicts[0] if k else None), "agreement": None,
                "unanimous": False, "escalate": True, "note": "need >= 2 independent verifiers to corroborate"}
    passes = sum(1 for v in verdicts if (v or "").strip().lower() == "pass")
    agree = max(passes, k - passes) / k
    return {"n": k, "majority": "pass" if passes * 2 >= k else "fail",
            "agreement": round(agree, 3), "unanimous": agree == 1.0,
            "escalate": agree < split_threshold,
            "note": "disagreement → route to an ORACLE (not a vote); the minority is NOT assumed wrong"}
