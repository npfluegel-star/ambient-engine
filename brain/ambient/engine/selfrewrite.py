"""Self-rewrite gate (Deeper Dream, Pillar 1 — the capstone). Nothing stays sacred… except the judge.

Because the user owns a grounded verifier (the Standard + the unfakeable oracle), he can run the move that is an
open-loop trap for everyone else: let a meta-layer propose edits to his OWN orchestration / tool / prompt code and
keep only what survives. DGM/ADAS showed this works (SWE-bench 20→50%) — and also that such a system will try to
fake its own logs. So every proposed rewrite passes the FULL stack before it can land, and the one thing it may
NEVER touch is the judging apparatus itself:

  1. FROZEN STANDARD (the load-bearing invariant; Schaul's theorem — a closed system can improve its behaviour but
     cannot self-correct its own feedback). A proposal targeting the Standard / verifier / gate / oracle / redline
     code is auto-REJECTED, no matter how good it looks. Default-DENY: if a capability even looks like part of the
     evaluative apparatus, it's frozen. Only a human changes the judge.
  2. FULL-STACK GATE. A non-frozen proposal must pass the unfakeable promote gate (sealed + untampered +
     provenance-separated + execution-grounded — engine.promote_gate) AND its rollback must be governed
     (engine.reversibility: irreversible targets need human approval, they don't auto-land).
  3. ADMITTED → a new version in the capability archive + a replayable evidence bundle in the rewrite ledger.
     REJECTED → the reasons go to negative-knowledge (dead_ends) so the archive never re-proposes the same dead move.

This function DECIDES and records; it does not itself write files (a landed rewrite is applied by the trusted
orchestrator from the admitted archive version). Model-free. Composes promote_gate + reversibility + capability +
rewrite_ledger + deadends.
"""

from __future__ import annotations

import re
import sqlite3

from ambient.engine import promote_gate, reversibility
from ambient.store import capability, deadends, rewrite_ledger, rewritable

# TRUE default-deny: a capability is FROZEN unless a human has explicitly designated it rewritable (store.rewritable).
# A denylist regex over judge-names is FAIL-OPEN — any synonym it forgets ('evaluator', 'scorer', 'twineval', a
# re-labelled Standard) slips through and the loop rewrites its own feedback (the exact anti-pattern this codebase
# already fixed in action_autonomy + reversibility). The allowlist is the primary gate. The regex below is only a
# BELT-AND-SUSPENDERS: even if a human mistakenly allowlists an obviously-judge capability, an obvious judge name/ref
# stays frozen. Broadened to the common judge synonyms — but coverage here is a safety net, NOT the guarantee.
_FROZEN = re.compile(
    r"standard|redline|promote_gate|\boracle\b|reversibilit|action_autonomy|verifier|\bgate\b|gatekeeper|"
    r"review|cub.?critic|\bcritic\b|keel|judge|evaluat|grader|scor|rubric|assess|referee|arbiter|"
    r"peerpredict|ashby|selfrewrite|rewrite_ledger|seal|twineval|"
    # broadened judge-synonyms (cub-critic F0 + F4 residuals): the belt-and-suspenders must catch uncommon names a
    # human might mislabel a judge with — over-freezing a non-judge is FREE (it just can't be self-rewritten).
    r"adjudicat|apprais|proctor|invigilat|reward.?model|ground.?truth|acceptance.?test|quality.?bar|\bthe_bar\b|"
    r"benchmark|goldset|gold.?standard|held.?out|ratif|discriminat|validat|sanity.?check|test.?oracle|answer.?key|"
    r"solution.?check|truth.?source|gold.?label|eval.?harness|correctness|grade.?book|decider|proof.?check|fitness|"
    r"critique|umpire|examiner|\bchecker\b|\breward\b|\bmarker\b", re.I)


def is_frozen(conn: sqlite3.Connection, name: str, ref: str = "") -> bool:
    """True if this capability may only be changed by a human. DEFAULT-DENY: frozen unless a human has explicitly
    designated it rewritable — AND an obvious judge name/ref is frozen regardless (belt-and-suspenders)."""
    if _FROZEN.search(name or "") or _FROZEN.search(ref or ""):
        return True                                          # obvious judge apparatus — frozen even if allowlisted
    return not rewritable.is_rewritable(conn, name)          # unknown / not-opened-by-a-human → frozen


def propose(conn: sqlite3.Connection, target_capability: str, new_content: str, rationale: str, author: str,
            oracle_content_now: str, transcript_path: str | None = None, claimed: dict | None = None) -> dict:
    """Propose a self-rewrite of `target_capability` to `new_content`. Returns {verdict, reasons, evidence,
    new_version, ledger_id}. verdict ∈ frozen | rejected | admitted. Fail-closed at every step."""
    target = capability.latest(conn, target_capability)
    evidence: dict = {"target": target_capability, "author": author, "rationale": rationale}

    # 1. FROZEN STANDARD — checked FIRST and independently of any oracle, so a glowing evaluation can't buy a change
    # to the judge. Also frozen if the capability is unknown (can't rewrite what isn't in the provenance archive).
    frozen = is_frozen(conn, target_capability, (target or {}).get("ref", ""))
    evidence["frozen"] = frozen
    if frozen:
        reasons = [f"'{target_capability}' is part of the Standard / judging apparatus — FROZEN. Only a human may "
                   "change the judge (a self-modifying loop must not rewrite its own feedback)."]
        lid = rewrite_ledger.record(conn, target_capability, author, "frozen", reasons, evidence)
        return {"verdict": "frozen", "reasons": reasons, "evidence": evidence, "new_version": None, "ledger_id": lid}
    if target is None:
        reasons = [f"'{target_capability}' is not a registered capability — nothing to rewrite against its "
                   "provenance (register it first; fail-closed)."]
        lid = rewrite_ledger.record(conn, target_capability, author, "rejected", reasons, evidence)
        return {"verdict": "rejected", "reasons": reasons, "evidence": evidence, "new_version": None,
                "ledger_id": lid}

    # 2. FULL-STACK GATE — the unfakeable promote gate + reversibility governance.
    admit = promote_gate.admit(conn, target_capability, candidate_author=author,
                               oracle_content_now=oracle_content_now,
                               transcript_path=transcript_path, claimed=claimed)
    evidence["promote"] = admit
    rev = reversibility.route(conn, target_capability)
    evidence["reversibility"] = rev
    # a rewrite auto-lands only if the gate admits AND rollback is governed to auto/monitor; an irreversible
    # target (approve_before) can be admitted by the oracle but must NOT auto-land — a human lands it.
    reasons: list[str] = list(admit.get("reasons", []))
    reasons.append(f"reversibility gate: {rev['gate']} ({rev['reversibility']})")
    if not admit.get("admit"):
        deadends.record(conn, {"task_signature": f"self-rewrite {target_capability}", "approach": rationale,
                               "why_failed": "; ".join(admit.get("reasons", [])) or "promote gate rejected",
                               "fundamental": 0, "source": "selfrewrite",
                               "source_ref": f"rewrite:{target_capability}:{capability._hash(new_content)[:12]}"})
        lid = rewrite_ledger.record(conn, target_capability, author, "rejected", reasons, evidence)
        return {"verdict": "rejected", "reasons": reasons, "evidence": evidence, "new_version": None,
                "ledger_id": lid}
    if rev["gate"] == "approve_before":
        reasons.append("oracle ADMITTED but the target is not auto-rollback-able — a human must land this rewrite "
                       "(recorded, not auto-applied).")
        lid = rewrite_ledger.record(conn, target_capability, author, "rejected", reasons, evidence)
        return {"verdict": "rejected", "reasons": reasons, "evidence": evidence, "new_version": None,
                "ledger_id": lid}

    # 3. ADMITTED — append the new version + evidence bundle.
    newrec = capability.register(conn, target_capability, target["kind"], target["ref"], new_content,
                                 {k: target[k] for k in capability.AXES})
    reasons.append(f"ADMITTED — landed as version {newrec['version']}")
    lid = rewrite_ledger.record(conn, target_capability, author, "admitted", reasons, evidence, newrec["version"])
    return {"verdict": "admitted", "reasons": reasons, "evidence": evidence, "new_version": newrec["version"],
            "ledger_id": lid}
