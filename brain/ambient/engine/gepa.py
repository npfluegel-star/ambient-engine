"""GEPA — reflective, eval-gated, human-ratified evolution of the verifier rubric (Deeper Dream, Pillar 1).

A candidate rubric may improve the Standard only if it demonstrably AGREES WITH THE USER better than the current one —
measured on a HELD-OUT split of his certified judgments (the frozen gold), never on the data it was tuned against.
And because the rubric is part of the frozen judge, GEPA NEVER applies a change itself: a candidate that beats the
current rubric on held-out gold is emitted as a PROPOSAL for a human to ratify (engine ratify()). So the verifier
can get sharper over time without the loop ever rewriting its own feedback unratified.

Grounding (not an invented index): "agreement" = for a certified judgment where the user chose `steer` over a `rejected`
alternative, does the rubric score the chosen text as more aligned than the rejected one? Agreement rate on held-out
is the eval. The candidate-GENERATION step (reflect on where the current rubric mis-scores gold → mutate) is GEPA's
LLM reflector in production; here propose() takes the candidate as input so the harness — the EVAL GATE + human
ratification — is model-free and testable. Uses the real embedder (engine.semantic); fail-closed on thin gold.

HONEST SCOPE (what the eval is and is NOT): the held-out agreement gate is a SCREEN, not a proof. Because a rubric
scores by similarity to its own criteria, a sufficiently adversarial candidate can GAME it by memorising the gold —
verbatim copies are blocked (a leakage guard rejects a criterion near-identical to any gold text) and padding is
penalised (parsimony), but a paraphrased memorisation would still pass. So the eval only FILTERS obvious
non-improvements to lighten review; the actual safety gate is HUMAN RATIFICATION (the judge is frozen — ratify() is
the sole path that changes the active rubric). Corroboration, not certification.
"""

from __future__ import annotations

import math
import sqlite3

from ambient.engine import semantic
from ambient.store import judgments, rubric

MIN_HELD_OUT = 6          # too little held-out gold → cannot validate an improvement → do not propose (fail-closed)
MARGIN = 0.05             # candidate must beat current agreement by this much on held-out to be worth a proposal
LEAK_COS = 0.98           # a criterion this similar to ANY gold text is a memorised copy, not a generalising rule
PARSIMONY = 0.02          # each extra criterion over the current rubric must "pay for itself" by this much
MAX_PAIRS = 400           # cap the gold actually scored (most-recent) — bounds embed cost as the corpus grows


def _cosine(a: list[float], b: list[float]) -> float:
    num = sum(x * y for x, y in zip(a, b))
    da = math.sqrt(sum(x * x for x in a))
    db = math.sqrt(sum(y * y for y in b))
    return num / (da * db) if da and db else 0.0


def _emb(text: str, cache: dict):
    """Embed with a per-invocation memo — the same judgment text is embedded ONCE per propose()/reflect() call
    (the eval re-scores overlapping sets: held-out twice, gold for the leakage guard, etc.). A None result is
    cached too, so a down embedder isn't retried per occurrence."""
    if text not in cache:
        cache[text] = semantic.embed(text)
    return cache[text]


def _gold_pairs(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """Certified judgments where the user chose `steer` over an explicit `rejected` alternative — the (chosen, rejected)
    gold the rubric must rank correctly. Deterministic order (by id) so the train/held-out split is stable; capped
    to the MOST RECENT MAX_PAIRS so embed cost stays bounded as the corpus grows (older gold ages out of scoring)."""
    pairs = []
    for j in sorted(judgments.certified(conn, limit=2000), key=lambda r: r.get("id", 0)):
        chosen, rej = (j.get("steer") or "").strip(), (j.get("rejected") or "").strip()
        if chosen and rej:
            pairs.append((chosen, rej))
    return pairs[-MAX_PAIRS:]


def _agreement(criteria_vecs: list[list[float]], pairs: list[tuple[str, str]], cache: dict) -> float | None:
    """Fraction of gold pairs the rubric ranks correctly: score(chosen) > score(rejected), where score(text) = the
    max cosine similarity to any rubric criterion. None if it can't be computed (no criteria / embedder down)."""
    if not criteria_vecs or not pairs:
        return None
    correct = usable = 0
    for chosen, rej in pairs:
        vc, vr = _emb(chosen, cache), _emb(rej, cache)
        if vc is None or vr is None:
            continue
        sc = max(_cosine(vc, k) for k in criteria_vecs)
        sr = max(_cosine(vr, k) for k in criteria_vecs)
        usable += 1
        if sc > sr:
            correct += 1
    return (correct / usable) if usable else None


def _embed_all(criteria: list[str], cache: dict) -> list[list[float]]:
    return [v for v in (_emb(c, cache) for c in criteria) if v is not None]


def propose(conn: sqlite3.Connection, candidate: list[str]) -> dict:
    """Evaluate a CANDIDATE rubric against the current one on HELD-OUT certified judgments. If it beats the current
    rubric's agreement-with-the user by MARGIN (and enough held-out gold exists), emit a ratification proposal — NEVER
    applied here (the judge is frozen; a human ratifies). Returns {proposed: bool, reason, current_score,
    candidate_score, held_out_n, proposal_id?}."""
    if not semantic.available():
        return {"proposed": False, "reason": "embedder unavailable — cannot evaluate agreement (fail-closed)"}
    if not candidate or not any((c or "").strip() for c in candidate):
        return {"proposed": False, "reason": "empty candidate rubric"}
    cache: dict = {}                                  # embed each unique text once for this whole evaluation
    pairs = _gold_pairs(conn)
    # held-out = the second half by id (the eval split); the candidate is validated ONLY on data it wasn't tuned on.
    held_out = pairs[len(pairs) // 2:]
    if len(held_out) < MIN_HELD_OUT:
        return {"proposed": False,
                "reason": f"thin gold ({len(held_out)}/{MIN_HELD_OUT} held-out pairs) — cannot validate an "
                          "improvement, so no rubric change is proposed"}

    # LEAKAGE GUARD: a candidate criterion that is (near-)identical to any gold text is memorising the eval set, not
    # generalising — reject the whole proposal (this closes the confirmed verbatim-copy attack). Paraphrases still
    # pass, which is exactly why human ratification, not this eval, is the safety gate.
    cand_scorable = [c for c in candidate if (c or "").strip()]
    cand_vecs = _embed_all(cand_scorable, cache)
    gold_vecs = _embed_all([t for pair in pairs for t in pair], cache)
    if gold_vecs and cand_vecs:
        for cv in cand_vecs:
            if max(_cosine(cv, gv) for gv in gold_vecs) >= LEAK_COS:
                return {"proposed": False, "held_out_n": len(held_out),
                        "reason": "a candidate criterion is near-identical to a certified-judgment text — that's "
                                  "memorising the gold, not a generalising rule (leakage) — rejected"}

    current = rubric.get_active(conn)
    cur_score = _agreement(_embed_all(current, cache), held_out, cache) if current else 0.0
    cand_score = _agreement(cand_vecs, held_out, cache)
    if cand_score is None:
        return {"proposed": False, "reason": "candidate produced no scorable criteria"}
    if cur_score is None:
        cur_score = 0.0
    # PARSIMONY: max-cosine over criteria is monotonic, so extra criteria can only help — charge for them so a
    # candidate can't win by piling on rules. Each criterion beyond the current rubric's count must pay PARSIMONY.
    excess = max(0, len(cand_scorable) - len(current))
    effective = cand_score - PARSIMONY * excess
    beats = effective >= cur_score + MARGIN
    out = {"proposed": beats, "current_score": round(cur_score, 3), "candidate_score": round(cand_score, 3),
           "effective_score": round(effective, 3), "held_out_n": len(held_out)}
    if not beats:
        out["reason"] = (f"candidate agreement {cand_score:.3f} (effective {effective:.3f} after a parsimony "
                         f"charge on {excess} extra criteria) does not beat current {cur_score:.3f} by {MARGIN} on "
                         "held-out gold — not worth changing the judge")
        return out
    out["proposal_id"] = rubric.add_proposal(conn, candidate, cur_score, cand_score, len(held_out))
    out["reason"] = (f"candidate beats current on held-out gold ({cand_score:.3f} vs {cur_score:.3f}) — PROPOSED "
                     "for human ratification (not applied; the judge is frozen)")
    return out


_REFLECT_WATERMARK = "gepa.reflected_judgment_id"    # highest certified judgment id seen at last reflection
_MAX_EXAMPLES = 8


def _meta_get_int(conn: sqlite3.Connection, key: str) -> int:
    try:
        row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return int(row[0]) if row and row[0] is not None else 0
    except Exception:  # noqa: BLE001
        return 0


def _meta_set(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def _max_certified_id(conn: sqlite3.Connection) -> int:
    try:
        rows = judgments.certified(conn, limit=2000)
    except Exception:  # noqa: BLE001
        return 0
    return max((j.get("id", 0) for j in rows), default=0)


def reflect(conn: sqlite3.Connection) -> dict:
    """GEPA's candidate GENERATOR — the self-firing half. When NEW certified judgments have accrued, ask the local
    model to articulate GENERALISING criteria that explain the cases the current rubric mis-scores, then run them
    through propose() (held-out + leakage + parsimony gates). A proposal, if any, still needs human ratification —
    so this is safe to auto-run (it can only ever QUEUE a proposal, never change the frozen judge). Fail-open;
    watermarked so it doesn't re-reflect on unchanged gold. Returns {reflected, reason, ...propose output}."""
    from ambient.llm import ollama_client

    if not semantic.available() or not ollama_client.available():
        return {"reflected": False, "reason": "model/embedder unavailable"}
    cur_max = _max_certified_id(conn)
    last = _meta_get_int(conn, _REFLECT_WATERMARK)
    if cur_max <= last:
        return {"reflected": False, "reason": "no new certified judgments since last reflection"}

    pairs = _gold_pairs(conn)
    train = pairs[:len(pairs) // 2]                   # reflect on TRAIN only — the eval split stays unseen
    if len(train) < 3:
        _meta_set(conn, _REFLECT_WATERMARK, cur_max); conn.commit()
        return {"reflected": False, "reason": "too little training gold to reflect on"}
    current = rubric.get_active(conn)
    cache: dict = {}
    cur_vecs = _embed_all(current, cache)
    # the cases the current rubric gets WRONG (or all of them, if there's no rubric yet) — what to learn from
    misses = []
    for chosen, rej in train:
        if not cur_vecs:
            misses.append((chosen, rej))
        else:
            vc, vr = _emb(chosen, cache), _emb(rej, cache)
            if vc and vr and max(_cosine(vc, k) for k in cur_vecs) <= max(_cosine(vr, k) for k in cur_vecs):
                misses.append((chosen, rej))
    misses = misses[:_MAX_EXAMPLES]
    if not misses:
        _meta_set(conn, _REFLECT_WATERMARK, cur_max); conn.commit()
        return {"reflected": False, "reason": "current rubric already separates the training gold"}

    ex = "\n".join(f'{i+1}. PREFERRED: "{c[:160]}"\n   REJECTED: "{r[:160]}"' for i, (c, r) in enumerate(misses))
    prompt = (
        "the user made these judgment calls (he PREFERRED the first option over the REJECTED one each time):\n\n"
        f"{ex}\n\n"
        "Write 1-3 GENERAL principles that explain WHY he preferred those — the durable rule behind the choices, "
        "not a restatement of any example. Each principle on its own line, prefixed with '- ', under 12 words. "
        "State the rule abstractly (do NOT quote the examples).")
    out = ollama_client.generate(prompt, num_predict=200, timeout=45.0)
    if not out:
        return {"reflected": False, "reason": "model returned nothing"}
    criteria = [ln.lstrip("-• ").strip() for ln in out.splitlines()
                if ln.strip().startswith(("-", "•")) and len(ln.strip()) > 3][:3]
    if not criteria:
        criteria = [ln.strip() for ln in out.splitlines() if 3 < len(ln.strip()) < 120][:2]
    if not criteria:
        return {"reflected": False, "reason": "could not parse criteria from the model"}

    candidate = current + criteria
    res = propose(conn, candidate)                    # the eval gate (leakage/parsimony/held-out) decides
    _meta_set(conn, _REFLECT_WATERMARK, cur_max)
    conn.commit()
    return {"reflected": True, "candidate_criteria": criteria, **res}


def ratify(conn: sqlite3.Connection, proposal_id: int, ratified_by: str) -> dict:
    """A HUMAN lands a proposed rubric change — the only path that mutates the active rubric. `ratified_by` must be a
    human. Returns {ratified: bool, reason}."""
    p = rubric.get_proposal(conn, proposal_id)
    if not p:
        return {"ratified": False, "reason": f"no proposal #{proposal_id}"}
    if p["status"] != "proposed":
        return {"ratified": False, "reason": f"proposal #{proposal_id} already {p['status']}"}
    if not (ratified_by or "").strip():
        return {"ratified": False, "reason": "ratified_by is required — only a human may change the judge"}
    rubric.set_active(conn, p["candidate"], ratified_by)
    rubric.decide(conn, proposal_id, "ratified", ratified_by)
    return {"ratified": True, "reason": f"rubric #{proposal_id} ratified by {ratified_by} and is now active",
            "criteria": p["candidate"]}


def reject(conn: sqlite3.Connection, proposal_id: int, decided_by: str) -> dict:
    """A human declines a proposed rubric change."""
    p = rubric.get_proposal(conn, proposal_id)
    if not p or p["status"] != "proposed":
        return {"rejected": False, "reason": f"no pending proposal #{proposal_id}"}
    rubric.decide(conn, proposal_id, "rejected", decided_by or "human")
    return {"rejected": True, "reason": f"proposal #{proposal_id} rejected"}
