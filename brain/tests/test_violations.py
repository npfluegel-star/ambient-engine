"""LAW 6 — the violation detector + promotion ladder. A principle the gate keeps failing to prevent
(flagged turn + the user still intervened) recurs → surfaced for a promote|no verdict; only mechanizable ones
can become hooks. Mirrors the friction spine."""

from ambient.engine import violations as vio_engine
from ambient.store import episodes, violations


def _ep(store, principle, user_move, cls="redline", flagged=1, sid="s", i=0):
    episodes.record(store, {
        "session_id": sid, "ts": f"2026-07-14T00:00:{i:02d}Z",
        "situation": "s", "prior_action": "did the work", "user_action": user_move,
        "action_class": cls, "principle": principle, "flagged": flagged, "source": "claude"})


def test_detects_mechanizable_violation(store):
    # 3 flagged interventions about committing without testing → a promotable candidate
    for i in range(3):
        _ep(store, "shipped without running the tests", "run the tests before you commit next time", i=i)
    store.commit()
    cands = vio_engine.scan(store, min_count=3)
    assert len(cands) == 1
    c = cands[0]
    assert c["principle_id"] == "feedback-verify-before-commit"
    assert c["mechanizable"] == 1 and c["hook_kind"]
    assert c["score"] == 6.0  # count(3) × 2 (mechanizable)


def test_only_interventions_count_and_flagged_is_irrelevant(store):
    # non-intervention (commit) never counts; a flagged=0 intervention DOES (flagged is the gate's
    # true-positive predicate, NOT a failure filter — see engine docstring).
    for i in range(3):
        _ep(store, "fine, committed the work", "great", cls="commit", flagged=1, i=i)      # excluded
    for i in range(3, 6):
        _ep(store, "the visuals are AI slop, design it", "make it designed", cls="redline", flagged=0, i=i)
    store.commit()
    cands = vio_engine.scan(store, min_count=3)
    assert len(cands) == 1 and "slop" in cands[0]["principle_text"]   # only the unflagged redline group


def test_below_threshold_not_surfaced(store):
    for i in range(2):
        _ep(store, "shipped without running the tests", "run the tests before you commit", i=i)
    store.commit()
    assert vio_engine.scan(store, min_count=3) == []


def test_non_mechanizable_recurs_but_not_promotable(store):
    for i in range(4):
        _ep(store, "the visuals are AI slop, design it properly", "make it look designed", i=i)
    store.commit()
    cands = vio_engine.scan(store, min_count=3)
    assert len(cands) == 1
    assert cands[0]["mechanizable"] == 0 and cands[0]["hook_kind"] is None
    assert cands[0]["score"] == 4.0  # count(4) × 1


def test_verdict_promote_rate_and_dedup(store):
    for i in range(3):
        _ep(store, "shipped without running the tests", "run the tests before you commit", i=i)
    store.commit()
    vio_engine.scan(store, min_count=3)
    assert violations.record_verdict(store, "feedback-verify-before-commit", "promote", "yes, hook it")
    # re-scan must preserve the verdict while refreshing the count
    vio_engine.scan(store, min_count=3)
    graded = violations.list_graded(store)
    assert len(graded) == 1 and graded[0]["verdict"] == "promote"
    assert violations.summary(store)["promote_rate"] == 1.0
    assert violations.list_open(store) == []   # the graded candidate is out of the open queue


def test_skips_principleless_episodes_no_unspecified_bucket(store):
    # episodes with no inferred principle must NOT collapse into one "unspecified" candidate (noise).
    for i in range(4):
        _ep(store, "", "some correction", cls="correct", i=i)   # blank principle
    store.commit()
    assert vio_engine.scan(store, min_count=3) == []


def test_empty_safe(store):
    assert vio_engine.scan(store) == []
    assert violations.summary(store)["promote_rate"] is None
