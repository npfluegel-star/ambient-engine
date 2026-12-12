"""The Flower F1 — the concurrency substrate: the streaming petal pool + the continuous selector (engine/flower.py).
Petals feed the pool concurrently; the center drains it every tick (no barrier), advancing verified candidates and
cross-pollinating (ideas→stances, refutations→dead-ends, nodes→staged) — with the STEM checked first, every tick."""

import pytest

from ambient.engine import flower
from ambient.store import brace as brace_store, run as run_store, petal_pool, flower_control, global_budget

_PASS = {"passed": True}
_CRIT = {"verdict": "pass", "confidence": 0.9}


def _run(store, rid="r1"):
    brace_store.set_brace(store, rid, "grow the flower")
    ids = run_store.add_plan(store, rid, [{"key": "a", "title": "petal a"}])
    return rid, ids


# --- petal pool: streaming, consume-once ----------------------------------------------------------
def test_deposit_and_stream_unconsumed(store):
    rid, _ = _run(store)
    petal_pool.deposit(store, rid, "idea", {"stance": "what if X"}, petal="scout")
    petal_pool.deposit(store, rid, "refutation", {"why_failed": "crashes on None"}, petal="critic")
    assert len(petal_pool.unconsumed(store, rid)) == 2
    assert len(petal_pool.unconsumed(store, rid, "idea")) == 1


def test_consume_is_once_and_idempotent(store):
    rid, _ = _run(store)
    pid = petal_pool.deposit(store, rid, "node", {"n": 1}, petal="speculate")
    petal_pool.consume(store, pid, {"staged": True})
    assert petal_pool.unconsumed(store, rid) == []          # gone from the stream
    petal_pool.consume(store, pid, {"staged": "again"})     # re-consume is a no-op (keeps first outcome)
    assert petal_pool.counts(store, rid)["consumed"].get("node") == 1


# --- flower.should_bloom: the stem gate -----------------------------------------------------------
def test_should_bloom_blocks_on_kill_switch(store):
    flower_control.halt(store, "test")
    assert flower.should_bloom(store)["ok"] is False


def test_should_bloom_blocks_on_global_budget(store):
    global_budget.bump(store, tokens=25_000_000)            # over the day ceiling
    assert flower.should_bloom(store)["ok"] is False


def test_bloom_plan_sizes(store):
    assert flower.bloom_plan("none")["builders"] == 0
    assert flower.bloom_plan("full")["builders"] >= 3 and flower.bloom_plan("full")["scouts"] >= 1
    assert flower.bloom_plan("garbage") == flower.bloom_plan("none")   # unknown → don't swarm


# --- flower.select_tick: stem first, then metabolize the pool --------------------------------------
def test_select_tick_halts_on_kill_switch_before_anything(store):
    rid, _ = _run(store)
    flower_control.halt(store, "kill")
    assert flower.select_tick(store, rid, iteration=1)["action"] == "halt"


def test_select_tick_halts_on_global_budget(store):
    rid, _ = _run(store)
    global_budget.bump(store, tokens=25_000_000)
    assert flower.select_tick(store, rid, iteration=1)["action"] == "halt"


def _green_transcript(tmp_path):
    """A real session log showing a green pytest run — the flower now REQUIRES one (a cascade dict alone is a
    self-report the session writes about itself)."""
    import json as _json
    p = tmp_path / "builder.jsonl"
    p.write_text("\n".join([
        _json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "python -m pytest -q"}}]}}),
        _json.dumps({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "b1", "content": "7 passed in 0.2s", "is_error": False}]}}),
    ]) + "\n")
    return str(p)


def test_select_tick_advances_a_verified_candidate(store, tmp_path):
    rid, ids = _run(store)
    # a build petal + critic petal already produced a verified, provenance-separated candidate into the pool
    petal_pool.deposit(store, rid, "candidate", {
        "item_id": ids[0], "cascade_result": _PASS, "critic_verdict": _CRIT,
        "built_by": "builder-1", "scored_by": "critic-2",
        "transcript_path": _green_transcript(tmp_path), "claimed": {"tests_run": True}}, petal="build")
    tick = flower.select_tick(store, rid, iteration=1)
    assert run_store.get(store, ids[0])["status"] == "done"                 # advanced live
    assert tick["advanced"] and tick["advanced"][0]["status"] == "done"
    assert petal_pool.unconsumed(store, rid, "candidate") == []             # consumed — no double-process


def test_select_tick_will_not_advance_on_a_cascade_dict_alone(store):
    """The fabricated-green hole: a session deposits a hand-written green cascade+critic with no run log."""
    rid, ids = _run(store)
    petal_pool.deposit(store, rid, "candidate", {
        "item_id": ids[0], "cascade_result": _PASS, "critic_verdict": _CRIT,
        "built_by": "builder-1", "scored_by": "critic-2"}, petal="build")
    tick = flower.select_tick(store, rid, iteration=1)
    assert run_store.get(store, ids[0])["status"] != "done"
    assert "not execution-grounded" in tick["advanced"][0]["reason"]


def test_select_tick_cross_pollinates(store):
    rid, ids = _run(store)
    petal_pool.deposit(store, rid, "idea", {"stance": "try a trie"}, petal="scout", item_id=ids[0])
    petal_pool.deposit(store, rid, "refutation", {"approach": "naive", "why_failed": "O(n^2)"}, petal="critic")
    petal_pool.deposit(store, rid, "node", {"next": "wire mcp"}, petal="speculate")
    tick = flower.select_tick(store, rid, iteration=1)
    assert len(tick["reseed_stances"]) == 1 and tick["reseed_stances"][0]["stance"]["stance"] == "try a trie"
    assert len(tick["dead_ended"]) == 1                                     # refutation → dead-end
    assert len(tick["staged_nodes"]) == 1                                   # speculator node staged
    assert petal_pool.unconsumed(store, rid) == []                         # all drained this tick


def test_self_scored_candidate_in_pool_does_not_advance(store):
    rid, ids = _run(store)
    petal_pool.deposit(store, rid, "candidate", {
        "item_id": ids[0], "cascade_result": _PASS, "critic_verdict": _CRIT,
        "built_by": "agent-x", "scored_by": "agent-x"}, petal="build")   # same identity → not independent
    flower.select_tick(store, rid, iteration=1)
    assert run_store.get(store, ids[0])["status"] != "done"                 # separation-of-duty held in the flower too


# --- REGRESSION: cub-critic F1 findings ------------------------------------------------------------
def test_malformed_candidate_does_not_crash_starve_or_wedge(store):
    # critic CRITICAL: a candidate with a nonexistent item_id used to crash select_tick, starve the other kinds,
    # and never get consumed → re-crash forever. Now: per-item skip, others still processed, consumed once.
    rid, ids = _run(store)
    petal_pool.deposit(store, rid, "candidate", {"item_id": 999999, "cascade_result": _PASS,
                       "critic_verdict": _CRIT, "built_by": "b", "scored_by": "c"}, petal="build")
    petal_pool.deposit(store, rid, "idea", {"stance": "still processed"}, petal="scout")
    petal_pool.deposit(store, rid, "refutation", {"why_failed": "x"}, petal="critic")
    tick = flower.select_tick(store, rid, iteration=1)                  # must NOT raise
    assert tick["advanced"][0]["status"] in ("skipped", "errored")     # bad candidate skipped, not crashed
    assert len(tick["reseed_stances"]) == 1 and len(tick["dead_ended"]) == 1   # others NOT starved
    assert petal_pool.unconsumed(store, rid) == []                     # bad candidate consumed → no re-crash wedge
    flower.select_tick(store, rid, iteration=2)                        # second tick is clean (nothing to re-crash on)


def test_claim_is_atomic_no_double_process(store):
    rid, _ = _run(store)
    pid = petal_pool.deposit(store, rid, "idea", {"stance": "x"}, petal="scout")
    assert petal_pool.claim(store, pid) is True
    assert petal_pool.claim(store, pid) is False                       # second claim loses — no double-reseed


@pytest.mark.parametrize("garbage", [123, {"a": 1}, ["x"], 3.14])
def test_bloom_plan_never_crashes_on_non_string(store, garbage):
    assert flower.bloom_plan(garbage) == flower.bloom_plan("none")     # no AttributeError; default-deny
