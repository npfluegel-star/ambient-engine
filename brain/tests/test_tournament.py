"""Phase B — same-task best-of-N tournament. Generate abundantly, verify-select: only a VERIFIED candidate can win;
an all-failed population has no winner (never ship a loser). Losers' approaches are harvested to the scout pool."""

from ambient.engine import scouts, tournament
from ambient.store import scout_ideas
from ambient.store import tournament as tstore


def _start(conn, task):
    return tstore.start(conn, task, scouts.task_signature(task), n=3)


def _cand(conn, tid, approach, score, verified, built_by="builder_a", scored_by="orchestrator"):
    return tstore.record_candidate(conn, tid, approach, score=score, verified=verified,
                                   built_by=built_by, scored_by=scored_by)["id"]


def test_briefs_are_diverse_stances():
    b = tournament.briefs("build a rate limiter", n=8)
    assert len(b) == 8 and len({x["stance"] for x in b}) == 8   # 8 distinct stances, not 8 variations of one


def test_briefs_clamped():
    assert len(tournament.briefs("t", n=99)) == 10 and len(tournament.briefs("t", n=1)) == 2


def test_score_requires_cascade_pass_and_no_refute():
    assert tournament.score({"passed": False}, {"confidence": 0.9})["verified"] is False
    assert tournament.score({"passed": True}, {"verdict": "fail"})["verified"] is False
    # an explicit affirmative verdict is required (a bare confidence with no verdict does NOT affirm — audit #5)
    assert tournament.score({"passed": True}, {"confidence": 0.8})["verified"] is False
    good = tournament.score({"passed": True}, {"verdict": "pass", "confidence": 0.8})
    assert good["verified"] is True and good["score"] == round(0.5 + 0.5 * 0.8, 4)


def test_skipping_the_critic_is_not_verified(store):
    # REGRESSION (evaluator 0.92): a candidate with NO critic verdict was 'verified' on cascade-pass alone (absence
    # treated as pass, with a literally-false reason). Absence is NOT a pass.
    assert tournament.score({"passed": True})["verified"] is False
    assert tournament.score({"passed": True}, {})["verified"] is False
    assert "absence is not a pass" in tournament.score({"passed": True})["reason"]


def test_string_or_bad_confidence_does_not_crash(store):
    for bad in ("high", None, 2.5, -1, float("nan")):
        r = tournament.score({"passed": True}, {"verdict": "pass", "confidence": bad})
        assert r["verified"] is True and 0.5 <= r["score"] <= 1.0   # neutral 0.5 on bad conf, no crash


def test_a_builder_cannot_self_score_its_own_candidate(store):
    # REGRESSION (evaluator 0.92): no separation of duty — a builder could record {passed:True} for its own build.
    tid = _start(store, "build S")
    rec = tstore.record_candidate(store, tid, "self", score=0.99, verified=True,
                                  built_by="agent_x", scored_by="agent_x")     # SAME identity
    assert rec["verified"] is False and "self-scored" in rec["reason"]
    row = [c for c in tstore.candidates(store, tid) if c["id"] == rec["id"]][0]
    assert row["score"] == 0.0                                                  # can never win
    # an independently-scored one is fine
    rec2 = tstore.record_candidate(store, tid, "real", score=0.9, verified=True,
                                   built_by="agent_x", scored_by="orchestrator")
    assert rec2["verified"] is True


def test_select_winner_only_among_verified(store):
    tid = _start(store, "build X")
    _cand(store, tid, "mvp", score=0.9, verified=True)
    _cand(store, tid, "perf", score=0.95, verified=True)
    _cand(store, tid, "broken", score=0.99, verified=False)     # higher raw but UNVERIFIED → can't win
    sel = tournament.select_winner(store, tid)
    assert sel["winner"]["approach"] == "perf"
    assert abs(sum(sel["softmax_weights"].values()) - 1.0) < 1e-6


def test_all_failed_population_has_no_winner(store):
    tid = _start(store, "build Y")
    _cand(store, tid, "a", score=0.9, verified=False)
    _cand(store, tid, "b", score=0.8, verified=False)
    assert tournament.select_winner(store, tid)["winner"] is None   # never ship a loser


def test_harvest_losers_to_scout_pool(store):
    n = tournament.harvest_losers(store, "build Z",
                                  [{"approach": "the perf variant", "score": 0.8},
                                   {"approach": "the robust variant", "score": 0.7}])
    assert n == 2 and len(scout_ideas.for_task(store, scouts.task_signature("build Z"))) == 2


def test_unverified_candidate_score_forced_to_zero(store):
    tid = _start(store, "t")
    cid = _cand(store, tid, "x", score=0.99, verified=False)
    row = [c for c in tstore.candidates(store, tid) if c["id"] == cid][0]
    assert row["score"] == 0.0 and row["verified"] is False


def test_set_winner_discards_the_rest(store):
    tid = _start(store, "build W")
    w = _cand(store, tid, "winner", score=0.9, verified=True)
    _cand(store, tid, "loser", score=0.8, verified=True)
    tstore.set_winner(store, tid, w)
    cands = {c["approach"]: c["status"] for c in tstore.candidates(store, tid)}
    assert cands["winner"] == "winner" and cands["loser"] == "discarded"
