"""Phase D+E — speculative pre-execution + autonomous ambition. Both aggressive moves are fail-closed at the safety
core: speculation only on reversible+internal work (a wrong guess is a free discard); a bolder version is offered
only if verified + within taste + buildable."""

from ambient.engine import ambition, speculate
from ambient.store import action_trust


def test_may_speculate_only_reversible_internal(store):
    assert speculate.may_speculate(store, "refactor_the_parser")["ok"] is True     # reversible + internal
    for cls in ("send_email", "wire_transfer", "deploy_release", "export_customer_data", "close_position"):
        assert speculate.may_speculate(store, cls)["ok"] is False, cls             # never speculate the irreversible


def test_compound_outward_label_cannot_be_speculated(store):
    # REGRESSION (evaluator FAIL): a COMPOUND label pairing an internal verb with an outward object slipped the
    # substring allowlist ('format' matched) → speculation fired on an outward action. The outward-hint screen closes it.
    for cls in ("format_export_customer_data", "generate_and_export_customer_records",
                "summarize_and_close_position", "extract_and_archive_and_purge_logs",
                "render_export_customer_data_report"):
        assert speculate.may_speculate(store, cls)["ok"] is False, cls


def test_speculate_commits_only_on_both_guards(store):
    assert speculate.resolve(prediction_matched=True, speculation_verified=True)["commit"] is True
    assert speculate.resolve(prediction_matched=True, speculation_verified=False)["commit"] is False
    assert speculate.resolve(prediction_matched=False, speculation_verified=True)["commit"] is False
    # truthy-non-bool must not commit (strict identity)
    assert speculate.resolve(prediction_matched=1, speculation_verified=1)["commit"] is False


def test_speculate_discard_reason_names_the_failure(store):
    r = speculate.resolve(prediction_matched=False, speculation_verified=True)
    assert "prediction did not hold" in r["reason"]


def _fake_move(move: str) -> dict:
    """The REAL shape of a `ceiling.digest()` element — see engine/ceiling.py:20, which is
    typed `-> list[dict[str, Any]]`. The previous version of these tests faked a
    `{"under_used": [str]}` dict, i.e. they asserted the same wrong contract the code had.
    That is why `bolder_brief` could raise AttributeError on every real call and still pass."""
    return {"technique": "subagent-fan-out", "rung": 4, "gap": 0.42,
            "recent_consistency": 0.58, "frontier_move": move}


def test_bolder_brief_is_grounded_not_fantasy(store, monkeypatch):
    # GROUNDED: the bolder bet is seeded from ceiling's REAL under-executed moves, never fabricated.
    # With a live ceiling signal, that exact move must lead the brief (not an invented grand vision).
    from ambient.engine import ceiling
    move = "fan out to N parallel agents"
    monkeypatch.setattr(ceiling, "digest", lambda conn: [_fake_move(move)])
    b = ambition.bolder_brief(store, "build a rate limiter")
    assert b["frontier_moves"] == [_fake_move(move)]                      # grounded in real data
    assert move in b["bolder"]                                            # that move actually leads the brief
    assert b["goal"] == "build a rate limiter"                            # original goal preserved


def test_bolder_brief_does_not_fabricate_without_signal(store, monkeypatch):
    # HONEST: no ceiling signal -> no invented frontier move (empty list), a generic axis-raise instead.
    from ambient.engine import ceiling
    monkeypatch.setattr(ceiling, "digest", lambda conn: [])
    b = ambition.bolder_brief(store, "build a rate limiter")
    assert b["frontier_moves"] == []                                      # nothing fabricated
    assert "raise one axis" in b["bolder"]


def test_bolder_brief_consumes_the_real_ceiling_shape(store):
    """NO MONKEYPATCH. `bolder_brief` must survive the actual `ceiling.digest` contract.

    Regression guard for the bug this pair of tests used to hide: `d.get(...)` on a list,
    swallowed by a bare `except Exception`, so `frontier_moves` was ALWAYS [] — identically in
    the broken and the working world. Mocked tests could never catch that; only calling the
    real function can."""
    b = ambition.bolder_brief(store, "build a rate limiter")
    assert isinstance(b["frontier_moves"], list)
    assert all(isinstance(m, dict) and "frontier_move" in m for m in b["frontier_moves"])
    assert "{" not in b["bolder"]        # no raw dict repr leaked into the prose


def test_bolder_offered_only_if_verified_taste_and_buildable():
    assert ambition.admit(verified=True, taste_flagged=False, buildable=True)["offer"] is True
    assert ambition.admit(verified=False, taste_flagged=False, buildable=True)["offer"] is False
    assert ambition.admit(verified=True, taste_flagged=True, buildable=True)["offer"] is False  # slop → no
    assert ambition.admit(verified=True, taste_flagged=False, buildable=False)["offer"] is False  # fantasy → no
    # truthy-non-bool verified must not offer
    assert ambition.admit(verified=1, taste_flagged=False, buildable=True)["offer"] is False


def test_bolder_brief_reads_as_a_sentence_with_no_goal(store):
    """`ceiling_context` folds this in with NO goal on purpose, so the empty case is the common one.
    It used to render "a bolder adjacent version of «»" straight onto the live Stop path."""
    b = ambition.bolder_brief(store, "")
    assert "«»" not in b["bolder"]
    assert "the work you just finished" in b["bolder"]
    assert "«a rate limiter»" in ambition.bolder_brief(store, "a rate limiter")["bolder"]
