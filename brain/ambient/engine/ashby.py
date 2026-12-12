"""Ashby's Law of Requisite Variety (Deeper Dream, Pillar 3) — the verifier must match the generator's variety.

"Only variety can absorb variety." Fan-out and stronger models multiply GENERATOR variety (more distinct
candidate behaviors to check); a fixed verifier does NOT scale with it, so it silently falls behind and starts
rubber-stamping — the moment the whole "oracle > model" bet quietly fails. Ashby says that when a regulator is
overwhelmed there are exactly TWO levers: GROW verifier variety (add checks / oracles / refuters — ratchet the
violation→hook ladder up) or ATTENUATE generator variety (narrower briefs, plan-gates, fewer parallel writers).

HONEST SCOPE: this is a decision-support PRIMITIVE, not automatic instrumentation or an enforcement gate. It
SCORES caller-supplied variety estimates into a keep-pace verdict + the two levers; it does NOT yet compute the
counts from real fan-out / check-tier state (that auto-instrumentation is unbuilt), and it does not force the
caller to act (it's a tool that must be consulted). It also treats each check as unit variety — independence is
asserted by the caller, not verified (10 redundant checks count the same as 3 orthogonal ones), so the estimate
is only as honest as the caller's counts. Use it to make a widening fan-out PROMPT an explicit ratchet-or-
attenuate decision; wiring it into the orchestrator to auto-count and gate is the next step. Model-free.
"""

from __future__ import annotations


def requisite_variety(generator_variety: int, verifier_variety: int, margin: float = 1.0) -> dict:
    """generator_variety = distinct candidate behaviors the generation side can produce this wave (proxy:
    fan-out width × distinct approaches). verifier_variety = distinct INDEPENDENT checks the verifier can bring
    (grounded checks + oracles + property/equiv tiers + refuters + peer verifiers). keeps_pace iff
    verifier_variety >= generator_variety * margin; otherwise returns the two Ashby levers, ranked."""
    gv = max(0, int(generator_variety))
    vv = max(0, int(verifier_variety))
    need = gv * margin
    keeps_pace = vv >= need
    deficit = max(0.0, need - vv)
    return {
        "generator_variety": gv, "verifier_variety": vv, "margin": margin,
        "keeps_pace": keeps_pace, "deficit": round(deficit, 2),
        "levers": [] if keeps_pace else [
            f"RATCHET: add {int(deficit) + 1} independent check(s)/oracle(s)/refuter(s) — grow verifier variety",
            f"ATTENUATE: narrow generator variety to <= {vv} (tighter briefs, fewer parallel writers, plan-gate)",
        ],
    }
