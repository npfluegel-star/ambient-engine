"""Generative scouts — the idea pool + fail-closed auto-integrate gate. A scout idea folds into a run ONLY on a
MEASURED win (never a claim); otherwise it's surface-only for the user's verdict."""

import pytest

from ambient.engine import scouts
from ambient.store import scout_ideas


def test_deposit_and_recall_by_task(store):
    n = scouts.deposit(store, "build a rate limiter", [
        {"kind": "alt_path", "idea_text": "use a token bucket instead of fixed window", "testable_gain": "smoother"},
        {"kind": "add_on", "idea_text": "expose per-key metrics"},
    ])
    assert n == 2
    ideas = scout_ideas.for_task(store, scouts.task_signature("build a rate limiter"))
    assert len(ideas) == 2
    assert ideas[0]["score"] >= ideas[1]["score"]                # testable_gain lifts rank


def test_deposit_is_deduped(store):
    for _ in range(3):
        scouts.deposit(store, "task x", [{"kind": "design", "idea_text": "same idea"}])
    assert len(scout_ideas.for_task(store, scouts.task_signature("task x"))) == 1


def test_brief_gives_distinct_generative_angles(store):
    briefs = scouts.brief("build a cache", k=4)
    assert len(briefs) == 4
    assert {b["kind"] for b in briefs} == set(scouts.KINDS)      # one per kind
    angles = [b["angle"] for b in briefs]
    assert all(a.strip() for a in angles)                       # every kind gets a real, non-empty angle
    assert len(set(angles)) == len(angles)                      # DISTINCT angles — generative diversity, not one repeated
    # generative framing = each angle proposes/explores, not "here is the answer" (the whole point of a scout)
    assert all(any(w in a.lower() for w in ("propose", "different", "what-if", "add-on", "design", "tangent"))
               for a in angles)


_EV = {"check": "pytest bench_ratelimit.py", "result": "1.0s -> 0.5s, 5 passed"}   # a structured measurement record


def test_auto_integrate_needs_independent_verifier_and_structured_evidence(store):
    scouts.deposit(store, "task", [{"kind": "alt_path", "idea_text": "faster algo", "testable_gain": "2x"}],
                   proposer="scout_a")
    # structured evidence + INDEPENDENT verifier → integrated
    r = scouts.consider(store, "alt_path", "faster algo", verified_by="orchestrator", evidence=_EV)
    assert r["integrated"] is True
    row = [i for i in scout_ideas.for_task(store, scouts.task_signature("task")) if i["kind"] == "alt_path"][0]
    assert row["status"] == "integrated" and "verified_by" in row["evidence"]


def test_scout_cannot_certify_its_own_idea(store):
    # REGRESSION (evaluator 0.9): the gate was an honor-system boolean — a scout could self-certify. Now the
    # verifier must be INDEPENDENT of the proposer.
    scouts.deposit(store, "t", [{"kind": "add_on", "idea_text": "self served"}], proposer="scout_x")
    r = scouts.consider(store, "add_on", "self served", verified_by="scout_x", evidence=_EV)   # same identity
    assert r["integrated"] is False and "INDEPENDENT" in r["reason"]
    r = scouts.consider(store, "add_on", "self served", verified_by="", evidence=_EV)          # anonymous
    assert r["integrated"] is False


def test_freeform_evidence_is_refused(store):
    scouts.deposit(store, "t", [{"kind": "design", "idea_text": "an idea"}], proposer="s")
    for bad in (None, {}, {"note": "trust me, 2x"}, {"check": "ran it"}, {"result": "good"}):
        r = scouts.consider(store, "design", "an idea", verified_by="v", evidence=bad)
        assert r["integrated"] is False                     # needs BOTH check + result, not prose


def test_integrating_a_nonexistent_idea_is_not_falsely_reported(store):
    # REGRESSION (evaluator 0.9, secondary): consider() returned integrated=True even when 0 rows changed.
    r = scouts.consider(store, "alt_path", "never deposited", verified_by="v", evidence=_EV)
    assert r["integrated"] is False and "no such idea" in r["reason"]
    assert scout_ideas.get(store, scouts._sig("alt_path", "never deposited")) is None


def test_user_verdict_cannot_override_an_integrated_idea(store):
    scouts.deposit(store, "t", [{"kind": "design", "idea_text": "the design"}], proposer="scout_a")
    scouts.consider(store, "design", "the design", verified_by="orchestrator", evidence=_EV)
    # a later 'no' verdict must not un-integrate a measured win
    assert scout_ideas.record_verdict(store, scouts._sig("design", "the design"), "no") is False
    row = scout_ideas.for_task(store, scouts.task_signature("t"))[0]
    assert row["status"] == "integrated"


def test_user_verdict_on_a_proposed_idea(store):
    scouts.deposit(store, "t", [{"kind": "tangent", "idea_text": "an interesting side path"}])
    assert scout_ideas.record_verdict(store, scouts._sig("tangent", "an interesting side path"), "pursue") is True
    assert not scout_ideas.list_open(store)                      # no longer un-decided


def test_bad_kind_rejected(store):
    with pytest.raises(ValueError):
        scout_ideas.upsert(store, {"signature": "x", "task_signature": "t", "kind": "rant", "idea_text": "no"})
