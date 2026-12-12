"""LAW 5 — the dead-ends (negative-knowledge) store: what was tried and WHY it failed, recalled per task.

Recall is SEMANTIC (embeddings) with token-overlap as the graceful fallback. Ollama is mocked so tests are
deterministic on any machine: `no_ollama` forces the token path; `fake_ollama` supplies a tiny deterministic
embedder to exercise the semantic path (incl. the paraphrase case the token path alone would miss)."""

import pytest

from ambient.llm import ollama_client
from ambient.store import deadends, episodes


@pytest.fixture()
def no_ollama(monkeypatch):
    monkeypatch.setattr(ollama_client, "available", lambda *a, **k: False)


# a deterministic stand-in embedder: map text → a bag over a fixed concept vocab, keyed on STEMS so a
# paraphrase (parser/parsing, bug/error) lands on the same concept → high cosine. Proves the semantic PATH
# handles paraphrase given any real semantic model (Ollama's quality is out of scope for a unit test).
_CONCEPTS = [("pars", ("pars",)), ("err", ("bug", "err")), ("reward", ("reward",)),
             ("model", ("model",)), ("calendar", ("calendar", "sync"))]


def _fake_embed(text: str):
    t = text.lower()
    return [1.0 if any(k in t for k in keys) else 0.0 for _, keys in _CONCEPTS]


@pytest.fixture()
def fake_ollama(monkeypatch):
    monkeypatch.setattr(ollama_client, "available", lambda *a, **k: True)
    monkeypatch.setattr(ollama_client, "embed", _fake_embed)


def _rec(store, task, approach, why, fundamental=0, source="manual"):
    return deadends.record(store, {"task_signature": task, "approach": approach, "why_failed": why,
                                   "fundamental": fundamental, "source": source})


def test_why_failed_is_required(store, no_ollama):
    with pytest.raises(ValueError):
        _rec(store, "wire the oracle into quorum", "did X", why="")
    with pytest.raises(ValueError):
        deadends.record(store, {"task_signature": "t", "approach": "a"})


def test_non_string_input_raises_valueerror_not_attributeerror(store, no_ollama):
    with pytest.raises(ValueError):
        deadends.record(store, {"task_signature": ["not", "a", "str"], "approach": "a", "why_failed": "w"})


def test_task_and_approach_required(store, no_ollama):
    with pytest.raises(ValueError):
        deadends.record(store, {"task_signature": "", "approach": "a", "why_failed": "because"})


def test_token_fallback_matches_when_ollama_down(store, no_ollama):
    _rec(store, "parse the unified diff for oracle weakening", "regex on +++ headers",
         why="missed the /dev/null deletion case")
    _rec(store, "train the reward model on gold", "used reviewer_confidence as a feature",
         why="self-preference bias")
    store.commit()
    hits = deadends.relevant(store, "how should I parse a unified diff")
    assert len(hits) == 1 and "regex on +++" in hits[0]["approach"]


def test_token_fallback_excludes_no_overlap(store, no_ollama):
    _rec(store, "train the reward model", "some approach", why="some reason")
    store.commit()
    assert deadends.relevant(store, "completely unrelated topic here") == []


def test_semantic_recall_surfaces_a_paraphrase(store, fake_ollama):
    # THE evaluator's case: a paraphrase that shares NO literal content words must still recall the dead-end.
    _rec(store, "fix the bug in the parser", "rewrote the tokenizer", why="wrong grammar assumption")
    _rec(store, "train the reward model on gold", "reviewer_confidence feature", why="self-preference")
    store.commit()
    hits = deadends.relevant(store, "resolve a parsing error")   # no shared word-forms with the stored sig
    assert len(hits) == 1 and "tokenizer" in hits[0]["approach"], "semantic recall must catch the paraphrase"


def test_fast_mode_skips_embed_token_only(store, fake_ollama):
    # the per-prompt hook path (semantic=False) must NOT touch the embedder even when it's available —
    # token-only recall, so a live/cold embed call can never tax a prompt.
    _rec(store, "fix the bug in the parser", "rewrote the tokenizer", why="wrong grammar")
    store.commit()
    # a paraphrase with no shared word-forms WOULD match semantically but must NOT under fast/token-only:
    assert deadends.relevant(store, "resolve a parsing error", semantic=False) == []
    # a token-overlapping query still surfaces under fast mode:
    assert deadends.relevant(store, "fix the parser bug right now", semantic=False)


def test_fundamental_boost_ranks_higher(store, no_ollama):
    _rec(store, "verify autonomous coding correctness", "trust two same-model passes agreeing",
         why="not independent evidence", fundamental=1)
    _rec(store, "verify autonomous coding correctness", "add a retry",
         why="transient flake", fundamental=0)
    store.commit()
    hits = deadends.relevant(store, "how to verify autonomous coding correctness")
    assert hits[0]["fundamental"] == 1


def _ep(store, cls, situation, prior, principle, i=0):
    episodes.record(store, {"session_id": "s", "ts": f"2026-07-14T00:00:{i:02d}Z", "situation": situation,
                            "prior_action": prior, "user_action": "scrap it", "action_class": cls,
                            "principle": principle, "source": "claude"})


def test_from_episodes_derives_abandoned_approaches_idempotently(store, no_ollama):
    _ep(store, "rebuild", "build the a partner-style deck", "cloned the a partner template", "cloning reads as AI slop", i=0)
    _ep(store, "pivot", "make the chart good", "used matplotlib defaults", "a .py script is the path to quality", i=1)
    _ep(store, "redline", "the visuals", "flat design", "not an abandoned approach — a quality note", i=2)
    _ep(store, "commit", "shipped", "did it", "not a dead end", i=3)
    store.commit()
    added = deadends.from_episodes(store)
    assert added == 2                                   # only rebuild + pivot become dead-ends
    assert deadends.from_episodes(store) == 0           # idempotent — re-scan adds nothing
    hits = deadends.relevant(store, "how should I build the deck")
    assert any("cloned the a partner" in h["approach"] for h in hits)


def test_from_episodes_skips_long_status_dumps(store, no_ollama):
    # prior_action holds the assistant's whole prior turn; a long status/debrief dump is NOT a crisp
    # approach and must be gated out (else the store fills with paragraph-long garbage).
    _ep(store, "rebuild", "ship the feature", "x" * 600, "some principle", i=0)   # 600-char blob → skipped
    _ep(store, "rebuild", "ship the feature", "used a global singleton", "shared mutable state", i=1)  # crisp → kept
    store.commit()
    assert deadends.from_episodes(store) == 1
    assert any("singleton" in h["approach"] for h in deadends.relevant(store, "ship the feature"))


def test_single_common_token_does_not_match(store, no_ollama):
    # one shared common word ("model") is NOT relevance — needs ≥2 distinctive tokens (anti-noise floor).
    _rec(store, "train the reward model on gold", "reviewer_confidence feature", why="self-preference")
    store.commit()
    assert deadends.relevant(store, "add a data model for the user profile") == []   # only "model" overlaps


def test_source_ref_dedups(store, no_ollama):
    a = deadends.record(store, {"task_signature": "wire the oracle", "approach": "call prove_pure",
                                "why_failed": "not on the trunk", "source": "cub", "source_ref": "cub:abc123"})
    b = deadends.record(store, {"task_signature": "wire the oracle", "approach": "call prove_pure",
                                "why_failed": "not on the trunk", "source": "cub", "source_ref": "cub:abc123"})
    store.commit()
    assert a == b and len(deadends.recent(store)) == 1   # identical record deduped, not duplicated


def test_recent_and_empty_safe(store, no_ollama):
    assert deadends.relevant(store, "anything") == [] and deadends.recent(store) == []
    _rec(store, "task one", "approach one", why="reason one")
    store.commit()
    assert len(deadends.recent(store)) == 1
