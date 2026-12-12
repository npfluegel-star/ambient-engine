"""The tool-scout scoreboard — what makes recommending on every prompt safe rather than reckless.

The scout is biased toward tool use and fires on every prompt. That is defensible only because every
recommendation is counted and its uptake back-filled. Without this table it is the violations-surface
failure (619 firings about a command that did not exist, unnoticed because uncounted) at several
hundred times the cost.
"""

import pytest

from ambient.store import tool_recommendations as tr

SHA = tr.sha("a prompt")


def _rec(tool, rank=1, kind="skill", **kw):
    return {"session_id": "s1", "prompt_sha": kw.pop("sha", SHA), "tool": tool, "kind": kind,
            "rank": rank, "reason": f"because {tool}", **kw}


def test_records_a_dispatch_in_rank_order(store):
    assert tr.record(store, [_rec("dataviz", 1), _rec("hallmark", 2)]) == 2
    s = tr.summary(store)
    assert s["recommendations"] == 2 and s["dispatches"] == 1


def test_an_honest_no_pick_is_recorded_not_discarded(store):
    """"The scout ran and found nothing" is the observation that stops a bias-to-tools recommender from
    looking like it always finds something. Dropping it makes the used-rate unreadable."""
    tr.record(store, [_rec("(none)", 0, kind="none")])
    s = tr.summary(store)
    assert s["no_pick_dispatches"] == 1 and s["no_pick_rate"] == 1.0


def test_no_pick_rate_is_the_honesty_signal(store):
    tr.record(store, [_rec("(none)", 0, kind="none", sha=tr.sha("p1"))])
    tr.record(store, [_rec("dataviz", 1, sha=tr.sha("p2"))])
    tr.record(store, [_rec("hallmark", 1, sha=tr.sha("p3"))])
    assert tr.summary(store)["no_pick_rate"] == pytest.approx(1 / 3, abs=0.01)


def test_prompt_text_is_never_stored(store):
    with pytest.raises(ValueError, match="sha256"):
        tr.record(store, [{"prompt_sha": "make the deck better", "tool": "hallmark"}])


def test_used_starts_null_and_is_reported_as_unmeasured(store):
    tr.record(store, [_rec("dataviz")])
    s = tr.summary(store)
    assert s["graded"] == 0
    assert s["tools"][0]["used_rate"] is None, "an unmeasured recommender must not read as a failing one"
    assert "not yet measured" in s["note"]


def test_marking_used_updates_only_the_ungraded_row(store):
    tr.record(store, [_rec("dataviz")])
    assert tr.mark_used(store, SHA, "dataviz", used=True) == 1
    assert tr.mark_used(store, SHA, "dataviz", used=False) == 0, "must not re-grade a graded row"
    assert tr.summary(store)["tools"][0]["used_rate"] == 1.0


def test_a_decline_records_the_reason(store):
    tr.record(store, [_rec("cub-do")])
    tr.mark_used(store, SHA, "cub-do", used=False, declined_why="way too heavy for a one-line fix")
    row = store.execute("SELECT used, declined_why FROM tool_recommendations").fetchone()
    assert row[0] == 0 and "too heavy" in row[1]


def test_a_tool_recommended_and_never_taken_is_flagged_for_demotion(store):
    """THE prune signal. A tool recommended repeatedly and never used is a bad recommendation, and it
    gets demoted from evidence rather than from opinion."""
    for i in range(tr.DEMOTE_AFTER_UNUSED):
        sha = tr.sha(f"p{i}")
        tr.record(store, [_rec("vercel:deploy", sha=sha)])
        tr.mark_used(store, sha, "vercel:deploy", used=False)
    tool = [t for t in tr.summary(store)["tools"] if t["tool"] == "vercel:deploy"][0]
    assert tool["demote"] is True


def test_unmeasured_is_never_mistaken_for_demotable(store):
    """graded-and-never-taken is a signal; never-graded is not. Confusing them would prune tools on the
    basis of missing data, which is how you delete something that works."""
    for i in range(tr.DEMOTE_AFTER_UNUSED + 4):
        tr.record(store, [_rec("brainstorming", sha=tr.sha(f"q{i}"))])
    tool = [t for t in tr.summary(store)["tools"] if t["tool"] == "brainstorming"][0]
    assert tool["demote"] is False and tool["used_rate"] is None


def test_scout_cost_is_counted_once_per_dispatch_not_per_pick(store):
    """Three picks from one dispatch cost one dispatch, not three. Triple-counting would make the bill
    look 3x worse and the feature look indefensible on a number that was never real."""
    tr.record(store, [_rec("a", 1, scout_tokens=3000), _rec("b", 2, scout_tokens=3000),
                      _rec("c", 3, scout_tokens=3000)])
    assert tr.summary(store)["scout_tokens_total"] == 3000


def test_per_day_cost_is_reported(store):
    tr.record(store, [_rec("dataviz", scout_tokens=2500)])
    day = tr.summary(store)["per_day"][0]
    assert day["dispatches"] == 1 and day["tokens"] == 2500


def test_an_unknown_kind_is_normalised_not_rejected(store):
    tr.record(store, [_rec("weird", kind="tesseract")])
    assert store.execute("SELECT kind FROM tool_recommendations").fetchone()[0] == "none"


def test_empty_dispatch_writes_nothing(store):
    assert tr.record(store, []) == 0
    assert tr.summary(store)["recommendations"] == 0


def test_the_same_advice_in_two_sessions_is_two_events(store):
    """The unique key is (session_id, prompt_sha, tool), not (prompt_sha, tool). The narrower key was
    idempotent but LOSSY: two sessions given an identical prompt collapsed to one row, silently
    undercounting dispatches. The same advice given twice IS two events."""
    tr.record(store, [{"session_id": "sess-A", "prompt_sha": SHA, "tool": "dataviz", "rank": 1}])
    tr.record(store, [{"session_id": "sess-B", "prompt_sha": SHA, "tool": "dataviz", "rank": 1}])
    assert store.execute("SELECT COUNT(*) FROM tool_recommendations").fetchone()[0] == 2


def test_re_mining_one_session_is_still_idempotent(store):
    """The looser key must not cost idempotency — scout-eval mines on every run."""
    row = [{"session_id": "sess-A", "prompt_sha": SHA, "tool": "dataviz", "rank": 1}]
    assert tr.record(store, row) == 1
    assert tr.record(store, row) == 0
