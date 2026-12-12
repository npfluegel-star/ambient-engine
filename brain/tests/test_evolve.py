"""Phase C — evolution: best-of-N becomes a breeding population. Parents are softmax-selected from VERIFIED
candidates only; next-gen briefs seed from parents; islands reset on stagnation; the run converges on diminishing
returns. Evolution can only breed from oracle-passed work (the safety invariant)."""

from ambient.engine import evolve, scouts
from ambient.store import tournament as tstore


def _start(conn, task="build a thing"):
    return tstore.start(conn, task, scouts.task_signature(task), 3)


def _cand(conn, tid, approach, score, verified):
    return tstore.record_candidate(conn, tid, approach, score=score, verified=verified,
                                   built_by="b:" + approach, scored_by="orch")["id"]


def test_parents_are_verified_only_and_softmax_weighted(store):
    tid = _start(store)
    _cand(store, tid, "good", 0.95, True)
    _cand(store, tid, "ok", 0.6, True)
    _cand(store, tid, "unverified_high", 0.99, False)     # highest raw but NOT verified → can't be a parent
    parents = evolve.select_parents(tstore.candidates(store, tid), k=3)
    assert [p["approach"] for p in parents] == ["good", "ok"]        # unverified excluded
    assert parents[0]["_weight"] > parents[1]["_weight"]             # softmax favors the higher scorer
    assert abs(sum(p["_weight"] for p in parents) - 1.0) < 1e-6


def test_next_generation_seeds_from_parents(store):
    tid = _start(store, "build a rate limiter")
    _cand(store, tid, "token bucket approach", 0.9, True)
    briefs = evolve.seed_next_generation(store, tid, "build a rate limiter", k=4)
    assert len(briefs) == 4
    assert all("IMPROVE on this parent" in b["instruction"] for b in briefs)
    assert any("token bucket approach" in b["instruction"] for b in briefs)


def test_generation_zero_falls_back_to_fresh_briefs(store):
    tid = _start(store)                                    # no verified candidates yet
    briefs = evolve.seed_next_generation(store, tid, "a new task", k=5)
    assert len(briefs) == 5 and all("stance" in b for b in briefs)   # fresh tournament briefs


def test_island_reset_on_stagnation():
    assert evolve.should_reset_island([0.7, 0.7, 0.7]) is True       # flat over patience → reset
    assert evolve.should_reset_island([0.7, 0.8, 0.9]) is False      # improving → keep


def test_convergence_on_diminishing_returns():
    assert evolve.converged([0.9, 0.9, 0.9, 0.9]) is True            # global best flat → stop
    assert evolve.converged([0.7, 0.8, 0.85, 0.9]) is False          # still climbing → continue


def test_no_verified_parents_gives_no_parents(store):
    tid = _start(store)
    _cand(store, tid, "a", 0.9, False)
    assert evolve.select_parents(tstore.candidates(store, tid), k=3) == []
