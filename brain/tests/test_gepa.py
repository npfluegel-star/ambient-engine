"""Pillar 1 (GEPA) — eval-gated, human-ratified rubric evolution. A candidate rubric is PROPOSED only if it agrees
with the user's certified judgments better on a HELD-OUT split, and it changes the (frozen) judge ONLY when a human
ratifies it. Uses a deterministic keyword-overlap stub for the embedder so the gate is tested without Ollama."""

import pytest

from ambient.engine import gepa
from ambient.store import judgments, rubric

_VOCAB = ["eval", "test", "held", "ground", "fast", "ship", "skip", "guess"]


def _stub_embed(text):
    t = (text or "").lower()
    return [1.0 if w in t else 0.0 for w in _VOCAB]


@pytest.fixture(autouse=True)
def _embedder(monkeypatch):
    monkeypatch.setattr(gepa.semantic, "available", lambda: True)
    monkeypatch.setattr(gepa.semantic, "embed", _stub_embed)


def _seed_gold(store, n=14):
    # n certified pairs: the user chose a GROUNDED/tested approach over a fast/guessed one.
    for i in range(n):
        jid = judgments.draft(store, {"session_id": f"s{i}", "kind": "taste",
                                      "context": "how to build it", "steer": "add a real eval, test on held-out ground truth",
                                      "rejected": "just ship fast, skip the test, guess", "why": "unverified",
                                      "dedup_key": f"g{i}"})
        judgments.certify(store, jid, "certify")
    store.commit()


def test_thin_gold_proposes_nothing(store):
    _seed_gold(store, n=4)                                  # held-out = 2 < MIN_HELD_OUT → cannot validate
    r = gepa.propose(store, ["add a real eval and test"])
    assert r["proposed"] is False and "thin gold" in r["reason"]


def test_better_rubric_is_proposed_not_applied(store):
    _seed_gold(store, n=14)
    r = gepa.propose(store, ["add a real eval", "test on held-out ground truth"])
    assert r["proposed"] is True and r["candidate_score"] > r["current_score"]
    assert "proposal_id" in r
    assert rubric.get_active(store) == []                  # NOT applied — the judge is untouched until ratified


def test_verbatim_memorization_is_rejected_as_leakage(store):
    # REGRESSION (evaluator 0.85): candidate = a real rubric + VERBATIM copies of the gold 'chosen' texts scored
    # 1.000 and passed — memorising the eval set, not generalising. The leakage guard must reject it.
    _seed_gold(store, n=14)
    memorized = ["add a real eval", "add a real eval, test on held-out ground truth"]   # 2nd = a verbatim gold text
    r = gepa.propose(store, memorized)
    assert r["proposed"] is False and ("leakage" in r["reason"] or "memoris" in r["reason"])
    assert not rubric.pending(store)                       # nothing queued for ratification


def test_parsimony_charges_extra_criteria(store):
    # padding the rubric with junk can't be free — a parsimony charge is applied to criteria beyond the current set.
    _seed_gold(store, n=14)
    r = gepa.propose(store, ["add a real eval", "test on held-out ground truth", "zzz irrelevant one", "qqq junk two"])
    assert r["effective_score"] < r["candidate_score"]     # the 4 extra criteria were charged


def test_non_improving_rubric_is_not_proposed(store):
    _seed_gold(store, n=14)
    r = gepa.propose(store, ["ship fast", "skip the test", "guess"])   # aligns with the REJECTED side
    assert r["proposed"] is False and "does not beat" in r["reason"]


def test_ratify_is_the_only_thing_that_changes_the_judge(store):
    _seed_gold(store, n=14)
    pid = gepa.propose(store, ["add a real eval", "test on held-out ground truth"])["proposal_id"]
    assert rubric.get_active(store) == []
    out = gepa.ratify(store, pid, ratified_by="owner")
    assert out["ratified"] is True
    assert rubric.get_active(store) == ["add a real eval", "test on held-out ground truth"]
    assert rubric.get_proposal(store, pid)["status"] == "ratified"


def test_ratify_requires_a_human(store):
    _seed_gold(store, n=14)
    pid = gepa.propose(store, ["add a real eval", "test on held-out ground truth"])["proposal_id"]
    assert gepa.ratify(store, pid, ratified_by="")["ratified"] is False
    assert rubric.get_active(store) == []                  # still unchanged


def test_reflect_auto_generates_and_queues_a_proposal(store, monkeypatch):
    # the SELF-FIRING half: new certified gold → the model articulates a generalising criterion → it goes through
    # the eval gate → a proposal is queued (never auto-applied). Model + embedder are stubbed.
    from ambient.llm import ollama_client
    monkeypatch.setattr(ollama_client, "available", lambda: True)
    monkeypatch.setattr(ollama_client, "generate",
                        lambda *a, **k: "- add a real eval\n- test on held-out ground truth")
    _seed_gold(store, n=14)
    r = gepa.reflect(store)
    assert r["reflected"] is True and r["proposed"] is True and "proposal_id" in r
    assert rubric.get_active(store) == []                # queued, NOT applied — human ratifies
    # watermark: no new gold on a second run → it doesn't re-reflect
    assert gepa.reflect(store)["reason"] == "no new certified judgments since last reflection"


def test_embeddings_are_deduped_per_evaluation(store, monkeypatch):
    # REGRESSION (evaluator 0.85): propose() re-embedded overlapping texts (held-out twice, gold for leakage, etc.)
    # — ~2.5x redundant at scale, threatening the nightly job. Each unique text must be embedded ONCE per call.
    seen = {"calls": 0, "texts": set()}
    base = _stub_embed

    def counting_embed(text):
        seen["calls"] += 1
        seen["texts"].add(text)
        return base(text)

    monkeypatch.setattr(gepa.semantic, "embed", counting_embed)
    _seed_gold(store, n=30)
    gepa.propose(store, ["add a real eval", "test on held-out ground truth"])
    assert seen["calls"] == len(seen["texts"])           # exactly one embed per unique text — zero redundancy


def test_gold_corpus_is_capped(store):
    assert gepa.MAX_PAIRS <= 1000                         # embed cost is bounded regardless of corpus growth


def test_reflect_skips_when_model_unavailable(store, monkeypatch):
    from ambient.llm import ollama_client
    monkeypatch.setattr(ollama_client, "available", lambda: False)
    _seed_gold(store, n=14)
    assert gepa.reflect(store)["reflected"] is False


def test_reject_leaves_judge_unchanged(store):
    _seed_gold(store, n=14)
    pid = gepa.propose(store, ["add a real eval", "test on held-out ground truth"])["proposal_id"]
    gepa.reject(store, pid, decided_by="owner")
    assert rubric.get_proposal(store, pid)["status"] == "rejected"
    assert gepa.ratify(store, pid, ratified_by="owner")["ratified"] is False   # can't ratify a rejected one
    assert rubric.get_active(store) == []
