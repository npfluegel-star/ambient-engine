"""drive_episodes store — dedup, claude-supersedes-qwen, validation."""

import pytest

from ambient.store import episodes


def _ep(**kw):
    base = {"session_id": "s1", "ts": "t1", "situation": "AI wrote a parser",
            "prior_action": "Edit parser.py", "user_action": "no, use the existing util instead",
            "action_class": "correct", "principle": "reuse over rewrite", "source": "qwen"}
    base.update(kw)
    return base


def test_record_and_summary(store):
    episodes.record(store, _ep())
    store.commit()
    s = episodes.summary(store)
    assert s["total"] == 1 and s["by_source"]["qwen"] == 1 and s["by_class"]["correct"] == 1


def test_qwen_does_not_double_a_decision_point(store):
    episodes.record(store, _ep())
    again = episodes.record(store, _ep(principle="different guess"))  # same session/ts/prompt
    store.commit()
    assert again is None                                    # dedup: qwen INSERT-OR-IGNORE
    assert episodes.summary(store)["total"] == 1


def test_claude_supersedes_qwen(store):
    episodes.record(store, _ep(source="qwen", action_class="continue"))
    episodes.record(store, _ep(source="claude", action_class="correct", principle="the real why"))
    store.commit()
    rows = episodes.all_episodes(store)
    assert len(rows) == 1                                   # same decision point, one row
    assert rows[0]["source"] == "claude" and rows[0]["action_class"] == "correct"


def test_qwen_does_not_clobber_claude(store):
    episodes.record(store, _ep(source="claude", action_class="correct"))
    episodes.record(store, _ep(source="qwen", action_class="continue"))
    store.commit()
    rows = episodes.all_episodes(store)
    assert len(rows) == 1 and rows[0]["source"] == "claude"  # claude stands


def test_validation(store):
    with pytest.raises(ValueError):
        episodes.record(store, _ep(user_action=""))
    with pytest.raises(ValueError):
        episodes.record(store, _ep(action_class="bogus"))
    with pytest.raises(ValueError):
        episodes.record(store, _ep(source="gpt"))


def test_embed_text_prefers_situation(store):
    assert episodes.embed_text({"situation": "S", "prior_action": "P"}) == "S"
    assert episodes.embed_text({"prior_action": "P"}) == "P"
