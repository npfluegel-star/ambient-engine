"""Ceiling-gate grounding — the endorsed-but-under-executed 'go bigger' nudge, empty-safe."""

from ambient.engine import ceiling


def test_digest_empty_safe_on_bare_db(store):
    # no style-gaps yet → empty (the gate just won't fire the ceiling lens)
    assert ceiling.digest(store) == []
    assert ceiling.digest_text(store) == ""


def test_digest_text_shape_when_moves_present(store, monkeypatch):
    from ambient.engine import mirror
    monkeypatch.setattr(mirror, "mirror", lambda conn: {"under_used": [
        {"technique": "subagent-fan-out", "gap": 0.23,
         "frontier_move": "fan out the independent slices to parallel subagents"}]})
    txt = ceiling.digest_text(store)
    assert "go BIGGER" in txt and "subagent-fan-out" in txt and "fan out the independent" in txt


#: Styles the user has explicitly REJECTED in /style-review. `gap.style_gaps` only walks
#: `styles.accepted(...)`, so these can never reach the ceiling and must NOT get a playbook
#: entry — nudging him on a style he declined is worse than not nudging at all.
_REJECTED_BY_NICK = {"checkpoint-with-tests"}


def test_every_measured_style_has_a_playbook_entry():
    """NO MONKEYPATCH — the check that would have caught the dead ceiling on day one.

    `mirror._under_used_frontier` looks a technique up by the DETECTOR's name
    (`drive/detectors.py` STYLE_TECHNIQUES) against `corner/playbook.py` PLAYBOOK, and a miss
    used to be dropped silently. The names diverged — detectors said `dont-thrash`, the
    playbook said `stop-flogging-a-stuck-model` — and since that row was the ONLY one of eight
    clearing the 0.15 gap threshold, `digest()` returned [] on every call for its last 97.
    Both tests above still pass in that world: one asserts the empty case, the other mocks the
    lookup away entirely. Only asserting the name contract catches it.
    """
    from ambient.corner.playbook import PLAYBOOK
    from ambient.drive.detectors import STYLE_TECHNIQUES

    missing = sorted(t.name for t in STYLE_TECHNIQUES
                     if t.name not in PLAYBOOK and t.name not in _REJECTED_BY_NICK)
    assert not missing, (
        f"measured styles with no playbook entry: {missing}. The ceiling can never nudge on "
        f"these — add a Technique (or an alias) in corner/playbook.py.")

    # The converse: never nudge on something he turned down.
    wrongly_present = sorted(_REJECTED_BY_NICK & set(PLAYBOOK))
    assert not wrongly_present, (
        f"playbook entries for styles the user rejected in /style-review: {wrongly_present}")


def test_under_used_frontier_consumes_real_style_gap_shape(store):
    """NO MONKEYPATCH. Feed `_under_used_frontier` the real `style_gaps` row shape and assert a
    known over-threshold style survives the PLAYBOOK lookup and comes back fully formed."""
    from ambient.engine import mirror

    gaps = [{"signature": "style:dont-thrash", "gap": 0.42, "recent_consistency": 0.58},
            {"signature": "style:verify-before-commit", "gap": 0.01}]   # under threshold → drops
    out = mirror._under_used_frontier(gaps)
    assert [m["technique"] for m in out] == ["dont-thrash"]
    assert out[0]["rung"] == 5
    assert out[0]["frontier_move"] and "{" not in out[0]["frontier_move"]  # no {evidence} leak
