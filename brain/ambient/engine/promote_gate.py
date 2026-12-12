"""The unfakeable promote gate (Deeper Dream, Pillar 5) — the ground-truth half that makes 24/7 promotion safe.

A promotion (a capability graduating to higher autonomy in the always-on organism) is admissible ONLY if a
ground-truth oracle PASSED and that pass is trustworthy — i.e. the candidate could not have GAMED it. Three
structural preconditions, each closing a known reward-hacking route:

  1. SEALED + UNTAMPERED — an oracle was sealed for this capability (store.oracle) and the oracle's content hash
     NOW still equals the hash pinned at seal time. Closes: the candidate editing/weakening the test.
  2. PROVENANCE-SEPARATED — the oracle's author differs from the candidate being judged. Closes: the candidate
     authoring its own lenient oracle (AlphaVerus: an agent that writes its own spec weakens it until it passes).
  3. EXECUTION-GROUNDED — the claimed pass is corroborated from the candidate's raw run log (engine.jsonl_verify),
     not its self-report. Closes: the candidate simply *claiming* the tests passed.

Honest scope: this enforces the preconditions that make a PASS unfakeable — it does NOT generate the oracle or
prove the oracle is STRONG (a well-formed but weak independent test still passes; that's the human's job at seal
time, and Ashby/peer-prediction cover verifier strength). Fail-closed: any missing precondition → not admitted.
Model-free; composes store.oracle + engine.jsonl_verify. Read-only w.r.t. the promotion decision it reports.

TRUST BOUNDARY (explicit): `admit()` receives the oracle's current content as `oracle_content_now`. The untampered
check proves only that THAT string hashes to the seal — it cannot prove the string is what actually ran. So
`oracle_content_now` MUST be sourced by a trusted party (the orchestrator reading the sealed `oracle_ref` from an
immutable/independent location), NEVER supplied by the candidate being judged; likewise `candidate_author` is the
orchestrator's honest label of who produced the candidate. And `store.oracle.seal()` has no access control of its
own — re-sealing is trusted to the caller (the seal_oracle MCP tool is the intended privileged surface). When this
gate is wired to a real caller, that caller — not this function — owns those boundaries.
"""

from __future__ import annotations

import sqlite3

from ambient.engine import jsonl_verify
from ambient.store import oracle as oracle_store


def admit(conn: sqlite3.Connection, capability: str, candidate_author: str, oracle_content_now: str,
          transcript_path: str | None = None, claimed: dict | None = None) -> dict:
    """Decide whether a promotion for `capability` may be admitted. `candidate_author` = who/what produced the
    thing being promoted; `oracle_content_now` = the oracle's CURRENT content (re-hashed and compared to the seal).
    If `transcript_path`+`claimed` are given, the oracle's pass is also execution-grounded via jsonl_verify.
    Returns {admit: bool, reasons: [str], checks: {...}}. Fail-closed — every precondition must hold."""
    sealed = oracle_store.get(conn, capability)
    reasons: list[str] = []
    checks: dict = {}

    checks["sealed"] = bool(sealed)
    if not sealed:
        return {"admit": False, "reasons": [f"no ground-truth oracle sealed for '{capability}' — nothing to "
                                             "promote against (fail-closed)"], "checks": checks}

    # 1. untampered — the oracle content must be byte-identical to what was sealed.
    now_hash = oracle_store.content_hash(oracle_content_now)
    checks["untampered"] = (now_hash == sealed["content_hash"])
    if not checks["untampered"]:
        reasons.append("oracle content changed since it was sealed (hash mismatch) — it may have been weakened; "
                       "re-seal explicitly if the change is intended")

    # 2. provenance-separated — the candidate must not have authored its own judge.
    checks["provenance_separated"] = (
        (candidate_author or "").strip().lower() != (sealed["author"] or "").strip().lower())
    if not checks["provenance_separated"]:
        reasons.append(f"oracle author ('{sealed['author']}') is the candidate itself — a self-authored oracle "
                       "is gameable (provenance not separated)")

    # 3. execution-grounded — if a run was provided, the claimed pass must be corroborated by the raw log. It is
    # NOT enough for `claimed` to be silent: jsonl_verify.verify() only checks keys that are PRESENT, so an empty
    # claim corroborates VACUOUSLY (all_corroborated stays True). Grounding therefore requires BOTH a substantive
    # assertion that the oracle ran (`tests_run is True`) AND that the log corroborates it — else fail-closed.
    if transcript_path is not None:
        c = claimed or {}
        asserts_ran = c.get("tests_run") is True
        v = jsonl_verify.verify(transcript_path, c)
        checks["execution_grounded"] = asserts_ran and bool(v.get("all_corroborated"))
        checks["verify"] = v
        if not checks["execution_grounded"]:
            if not asserts_ran:
                reasons.append("a run log was supplied but the claim asserts no oracle run (`tests_run` is not "
                               "True) — an empty claim corroborates vacuously, so this is NOT execution-grounded "
                               "(fail-closed)")
            else:
                reasons.append("the claimed oracle pass is NOT corroborated by the run log (self-reported only) — "
                               "see checks.verify")

    admit_ok = checks["untampered"] and checks["provenance_separated"] and checks.get("execution_grounded", True)
    if admit_ok:
        reasons.append("admitted — sealed, untampered, provenance-separated" +
                       (", execution-grounded" if transcript_path is not None else
                        " (no run log supplied — pass not execution-grounded)"))
    return {"admit": admit_ok, "reasons": reasons, "checks": checks, "sealed": sealed}
