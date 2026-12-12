"""Scouts engine — generative exploration alongside the core (Braced Core, Flexible Limbs).

The core build thread stays braced; scouts are the flexible limbs. This engine is the KEYLESS half a scout wave uses:
  - brief(): deterministic scaffolding — the angles K scouts should explore for a task (one per kind, cycled).
    (The actual fan-out is the orchestrator's job: it dispatches these as non-awaited Task subagents so the core never
    blocks — this engine can't spawn Claude agents.)
  - deposit(): fold scout outputs into the idea pool (store.scout_ideas), scored + deduped.
  - consider(): the AUTO-INTEGRATE GATE. Per the user, a scout idea folds into the run only if it BEATS the current path —
    and "beats" must be MEASURED, never asserted. So consider() is fail-closed: it integrates only when the caller
    passes `gain_verified=True` with the evidence that verified the idea's `testable_gain` (a test/eval/benchmark the
    orchestrator actually ran). No measurement → the idea stays `proposed` (surface-only) for the user's verdict. Same
    discipline as qd_archive (verified-only) and promote_gate (execution-grounded).

Model-free.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3

from ambient.store import scout_ideas

KINDS = scout_ideas.KINDS


def _sig(kind: str, idea_text: str) -> str:
    norm = " ".join((idea_text or "").lower().split())[:400]
    return hashlib.sha256(f"{kind}|{norm}".encode("utf-8")).hexdigest()[:16]


def task_signature(task: str) -> str:
    """A stable recall key for a build task (so a running core pulls the ideas about IT)."""
    return " ".join((task or "").lower().split())[:200]


def brief(task: str, k: int = 4) -> list[dict]:
    """K scout briefs for `task` — each a distinct GENERATIVE angle (cycled over the kinds). Deterministic; the
    orchestrator hands these to non-awaited Task subagents. NOT adversarial — 'here's another door', not 'you're wrong'."""
    if not (task or "").strip():
        raise ValueError("task is required")
    k = max(1, min(int(k), 12))
    angles = {
        "alt_path": "Propose a fundamentally DIFFERENT approach to the goal than the obvious one. What path is the "
                    "core not considering, and why might it be better?",
        "add_on": "Propose a high-leverage ADD-ON — a capability/feature adjacent to the goal that would multiply its "
                  "value for little extra cost.",
        "tangent": "Follow a WHAT-IF tangent — an adjacent problem this work exposes that's worth exploring, even if "
                   "off the direct path.",
        "design": "Propose a cleaner DESIGN — a structural/interface choice that would make the result more elegant, "
                  "reusable, or robust.",
    }
    out = []
    for i in range(k):
        kind = KINDS[i % len(KINDS)]
        out.append({"kind": kind, "task": task, "task_signature": task_signature(task),
                    "angle": angles[kind],
                    "instruction": "Return strict JSON {\"ideas\":[{\"kind\",\"idea_text\",\"rationale\","
                                   "\"testable_gain\"}]}. testable_gain = the MEASURABLE improvement you claim "
                                   "(what an eval/test would check). Be generative, concrete, and honest about the "
                                   "gain — no vague 'could be better'."})
    return out


def deposit(conn: sqlite3.Connection, task: str, ideas: list[dict], proposer: str | None = None) -> int:
    """Fold a scout's returned ideas into the pool. Each idea: {kind, idea_text, rationale?, testable_gain?, score?}.
    `proposer` = WHO scouted them (recorded so the auto-integrate gate can require an INDEPENDENT verifier — a scout
    must not certify its own idea). Deduped by (kind, idea) signature. Returns how many landed."""
    tsig = task_signature(task)
    n = 0
    for idea in ideas or []:
        kind = (idea.get("kind") or "").strip().lower()
        text = (idea.get("idea_text") or "").strip()
        if kind not in KINDS or not text:
            continue
        score = float(idea.get("score", 0.0)) or (0.5 + (0.3 if (idea.get("testable_gain") or "").strip() else 0.0))
        scout_ideas.upsert(conn, {
            "signature": _sig(kind, text), "task_signature": tsig, "kind": kind, "idea_text": text,
            "proposer": proposer, "rationale": idea.get("rationale"),
            "testable_gain": idea.get("testable_gain"), "score": score})
        n += 1
    conn.commit()
    return n


def _structured_evidence(evidence) -> bool:
    """Evidence must RECORD a measurement — a `check` (what was run) and a `result` (its outcome) — not be freeform
    prose. This raises the bar from 'any truthy value' to 'a measurement record'; it does NOT prove the result (see
    the gate's honest-scope note)."""
    return (isinstance(evidence, dict)
            and bool(str(evidence.get("check") or "").strip())
            and bool(str(evidence.get("result") or "").strip()))


def consider(conn: sqlite3.Connection, kind: str, idea_text: str, verified_by: str,
             evidence: dict | None = None) -> dict:
    """The AUTO-INTEGRATE GATE — fail-closed on THREE structural preconditions, each closing a real bypass:
      1. EXISTS — the idea must actually be in the pool (else a caller could fabricate an 'integrated' claim for a
         row that was never deposited/measured).
      2. INDEPENDENT — `verified_by` must be non-empty AND differ from the idea's recorded `proposer`. A scout (a
         generative LLM, possibly prompt-injected by what it scouted) must NOT certify its own idea; an independent
         party measured it. (Same provenance-separation as the promote gate.)
      3. STRUCTURED EVIDENCE — `evidence` must record a `check` (what was run) and a `result` (the outcome), not
         freeform prose.
    HONEST SCOPE (do not overclaim): the gate enforces independence + a measurement RECORD + existence — it does NOT
    re-run the benchmark, so it cannot prove the result is truthful. The trust boundary is that `verified_by` is a
    real independent measurer; for an UNFAKEABLE result, `evidence` should carry a transcript the caller has
    jsonl_verify check (the promote-gate path). Returns {integrated: bool, reason}."""
    sig = _sig((kind or "").strip().lower(), idea_text)
    row = scout_ideas.get(conn, sig)
    if row is None:
        return {"integrated": False, "signature": sig,
                "reason": "no such idea in the pool — deposit (and measure) it before integrating"}
    if row.get("status") == "integrated":
        return {"integrated": True, "signature": sig, "reason": "already integrated"}
    vb = (verified_by or "").strip()
    proposer = (row.get("proposer") or "").strip()
    if not vb or (proposer and vb.lower() == proposer.lower()):
        return {"integrated": False, "signature": sig,
                "reason": "auto-integrate needs an INDEPENDENT verifier — a scout cannot certify its own idea "
                          f"(proposer={proposer or 'unknown'}, verified_by={vb or 'none'})"}
    if not _structured_evidence(evidence):
        return {"integrated": False, "signature": sig,
                "reason": "evidence must record the measurement (a `check` that was run + its `result`), not a "
                          "claim — refusing to integrate on prose"}
    stamped = {**evidence, "verified_by": vb}
    if not scout_ideas.record_integration(conn, sig, json.dumps(stamped)):
        return {"integrated": False, "signature": sig, "reason": "idea vanished before integration (no row updated)"}
    return {"integrated": True, "signature": sig,
            "reason": f"independent measured win (verified_by={vb}) — folded into the run (evidence logged)"}
