"""Pillar 1 (POET) — the goldilocks self-curriculum. A challenge is worked on only while it's solvable-but-not-
trivial (MCC); as capability rises it graduates out, which is the signal to escalate. Solve-rate is a MEASURED
input, never self-report."""

import pytest

from ambient.engine import poet


def test_goldilocks_banding():
    assert poet.band(0.05) == "unsolved"      # too hard now
    assert poet.band(0.5) == "active"         # productive zone
    assert poet.band(0.95) == "too_easy"      # mastered


def test_only_goldilocks_challenges_enter_the_working_set(store):
    poet.admit(store, "too hard task", solve_score=0.05)
    poet.admit(store, "just right task", solve_score=0.5)
    poet.admit(store, "trivial task", solve_score=0.95)
    ws = poet.working_set(store)
    assert [c["challenge"] for c in ws] == ["just right task"]     # only the goldilocks one


def test_solve_score_must_be_a_rate(store):
    with pytest.raises(ValueError):
        poet.admit(store, "task", solve_score=1.7)


def test_nan_solve_score_does_not_misband_as_active():
    # NaN comparisons are all False → NaN would fall through band() to 'active'. Reject it instead.
    import math
    for bad in (float("nan"), float("inf"), -0.1, 1.5):
        with pytest.raises(ValueError):
            poet.band(bad)


def test_reconsider_rejects_a_bad_rate(store):
    cid = poet.admit(store, "hard", solve_score=0.05)["id"]
    with pytest.raises(ValueError):
        poet.reconsider(store, cid, solve_score=float("nan"))


def test_mastering_a_challenge_graduates_it(store):
    cid = poet.admit(store, "task", solve_score=0.5)["id"]
    r = poet.record_solution(store, cid, "a good solution", score=0.9, new_solve_score=0.92)
    assert r["graduated"] is True and r["best_updated"] is True
    assert poet.working_set(store) == []                          # left the active set...
    assert [c["id"] for c in poet.graduates(store)] == [cid]      # ...and is now an escalation seed


def test_best_solution_only_improves(store):
    cid = poet.admit(store, "task", solve_score=0.5)["id"]
    poet.record_solution(store, cid, "ok", score=0.6)
    assert poet.record_solution(store, cid, "worse", score=0.4)["best_updated"] is False


def test_a_parked_challenge_can_re_enter_when_capability_rises(store):
    cid = poet.admit(store, "hard task", solve_score=0.05)["id"]  # parked as unsolved
    assert poet.working_set(store) == []
    r = poet.reconsider(store, cid, solve_score=0.4)             # capability rose → now goldilocks
    assert r["in_curriculum"] is True and len(poet.working_set(store)) == 1
