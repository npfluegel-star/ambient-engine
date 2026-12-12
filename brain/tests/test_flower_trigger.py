"""Model-FREE properties of the daemon bloom trigger (engine.flower_trigger).

The suite is hermetic — conftest points Ollama at a dead host for every test — so this file asserts only what must
hold WITHOUT a model: the safety guarantees (fail-open to 'none', garbage guard) and parsing. The trigger's ACCURACY
against the user's real asks is a live-model eval and lives in scripts/eval_bloom_trigger.py (run by hand), not here — a
test that needs a running model would be non-deterministic and machine-dependent, which is exactly what conftest bans.
"""

import pytest

from ambient.engine import flower_trigger


def test_fails_open_to_none_when_model_is_down():
    """THE load-bearing safety property. With Ollama unavailable (conftest's default), a maximally build-shaped ask
    with build-shaped context must STILL return 'none' — the flower never blooms on a call the model couldn't make.
    A false 'none' is cheap (the user works normally); a false 'full' spends a swarm with no human veto."""
    r = flower_trigger.should_bloom("build a whole new engine and wire it in and migrate everything",
                                    prior_action="212 tests green, all oracles converge")
    assert r["size"] == flower_trigger.NONE and r["source"] == "fallback"


@pytest.mark.parametrize("junk", ["", "   ", "go", "ok", None])
def test_garbage_and_one_word_asks_are_none_by_guard(junk):
    """Empty / single-token asks never reach the model — 'none' by guard (source='guard'), no Ollama needed."""
    r = flower_trigger.should_bloom(junk)
    assert r["size"] == flower_trigger.NONE and r["source"] == "guard"


@pytest.mark.parametrize("raw,expected", [
    ('{"size":"full","why":"big build"}', ("full", "big build")),
    ('sure — {"size": "bud", "why": "one fix"} done', ("bud", "one fix")),   # tolerant of surrounding prose
    ('{"size":"NONE","why":""}', ("none", "")),                              # case-normalised
    ("no json here", ("", "")),                                              # → caller fails open
    ('{"size":"enormous"}', ("enormous", "")),                              # unknown size surfaced, caller rejects
])
def test_parse_extracts_or_fails_open(raw, expected):
    assert flower_trigger._parse(raw) == expected


def test_unknown_size_from_model_fails_open(monkeypatch):
    """If the model names a size outside {none,bud,full}, the trigger rejects it → 'none' (never blooms on garbage)."""
    monkeypatch.setattr("ambient.llm.ollama_client.available", lambda *a, **k: True)
    monkeypatch.setattr("ambient.llm.ollama_client.reason", lambda *a, **k: '{"size":"mega","why":"x"}')
    r = flower_trigger.should_bloom("do the thing", prior_action="context")
    assert r["size"] == flower_trigger.NONE and r["source"] == "fallback"


def test_model_decision_is_passed_through_when_valid(monkeypatch):
    """A well-formed model verdict flows through with source='model'."""
    monkeypatch.setattr("ambient.llm.ollama_client.available", lambda *a, **k: True)
    monkeypatch.setattr("ambient.llm.ollama_client.reason", lambda *a, **k: '{"size":"full","why":"overhaul"}')
    r = flower_trigger.should_bloom("kick off the overhaul", prior_action="the redesign is greenlit")
    assert r["size"] == flower_trigger.FULL and r["source"] == "model" and r["why"] == "overhaul"
