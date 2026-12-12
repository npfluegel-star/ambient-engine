"""The Flower F2 — the substantiveness sensor. It decides whether the flower blooms and how wide, with NO human veto
(the user chose fully-auto), so it must be conservative: a false 'none' is cheap (he just works normally), a false 'full'
spends real tokens. Default-deny on size; the budget ceiling is the backstop."""

import pytest

from ambient.engine import substance


# --- none: never swarm trivial work ---------------------------------------------------------------
@pytest.mark.parametrize("ask", [
    "move that file to src/",
    "rename the config",
    "show me the tests",
    "list the engines",
    "what's in config.py",
    "read the redactor",
    "where is the budget breaker",
    "cat the plan file",
    "how many tests are there",
    "explain the checkpoint axes",
])
def test_trivial_asks_never_bloom(ask):
    assert substance.size(ask)["size"] == substance.NONE


@pytest.mark.parametrize("ask", ["", "   ", "hi", "yo there", None])
def test_garbage_and_short_never_bloom(ask):
    assert substance.size(ask)["size"] == substance.NONE


def test_a_question_is_not_a_build():
    assert substance.size("does the budget breaker handle a negative delta")["size"] == substance.NONE


# --- bud: a small real change ---------------------------------------------------------------------
@pytest.mark.parametrize("ask", [
    "fix the parser bug",
    "refactor the redactor",
    "add a field to the schema",
])
def test_small_changes_get_a_bud(ask):
    assert substance.size(ask)["size"] == substance.BUD


# --- full: the whole swarm ------------------------------------------------------------------------
@pytest.mark.parametrize("ask", [
    "build a new verification engine and wire it into the loop, then add tests",
    "harden the redactor against evasion across the whole ingest pipeline and add an eval",
    "refactor the orchestrator architecture end-to-end and migrate every call site",
])
def test_substantive_asks_get_a_full_bloom(ask):
    r = substance.size(ask)
    assert r["size"] == substance.FULL and r["score"] >= substance._FULL_SCORE


def test_why_is_reported(ask="build a new parser engine and wire it into the pipeline, then add tests"):
    r = substance.size(ask)
    assert "build-verb" in r["why"] and "names-a-system" in r["why"] and "multi-step" in r["why"]


# --- deterministic: the sensor is pure-text (grounding removed — it added nothing on the user's labeled set) --------
def test_sizing_is_deterministic_and_conn_independent(store):
    ask = "build a new verification engine and wire it into the loop, then add tests"
    assert substance.size(ask)['size'] == substance.size(ask, store)['size'] == substance.FULL
