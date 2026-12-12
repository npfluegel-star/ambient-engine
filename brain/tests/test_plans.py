"""Plan-gold store: record verdicts, latest-verdict-per-plan, no coarse-key data loss.

Enforces the load-bearing invariants: record() is append-only, a re-grade of the SAME plan
appends a correction and the LATEST verdict wins on read, DISTINCT plans never collide (exact
content hash, not a coarse key — the judgments dedup-bug lesson), and verdict is validated.
"""

import sqlite3

import pytest

from ambient.store import plans

_TOPO = {"fan_out_width": 4, "depth": 3, "parallel_ratio": 0.6,
         "verify_gates": 2, "speculative_branches": 0, "task_count": 7}


def test_record_and_gold_row_roundtrip(store):
    pid = plans.record(store, "ship feature X", "decompose into 7 tasks, fan out 4", _TOPO, "accept")
    store.commit()
    assert pid
    gold = plans.gold_rows(store)
    assert len(gold) == 1
    assert gold[0]["label"] == 1 and gold[0]["weight"] == 1.0 and gold[0]["provenance"] == "gold"
    # topology round-trips as a parsed dict, and the featurizer sees the shape
    row = plans.latest(store)[0]
    assert row["topology"]["fan_out_width"] == 4
    assert gold[0]["features"]["fan_out_width"] == 4


def test_regrade_same_plan_appends_and_latest_wins(store):
    # append-only: a correction (accept -> reject) on the SAME plan does not overwrite; the
    # gold view takes the LATEST verdict per plan_id, never a self-contradictory pair.
    pid1 = plans.record(store, "task A", "plan A", _TOPO, "accept")
    pid2 = plans.record(store, "task A", "plan A", _TOPO, "reject", note="too shallow")
    store.commit()
    assert pid1 == pid2                                   # same plan -> same content hash
    assert store.execute("SELECT COUNT(*) c FROM plan_verdicts").fetchone()["c"] == 2  # both kept
    gold = plans.gold_rows(store)
    assert len(gold) == 1 and gold[0]["label"] == 0      # latest = reject, one row only
    assert plans.accept_rate(store) == {"n": 1, "accepts": 0, "accept_rate": 0.0}


def test_distinct_plans_never_collide(store):
    # DISTINCT plans (different text) get distinct ids — a coarse/truncated key must NOT drop
    # either. Two plans sharing a long identical prefix but differing at the end stay distinct.
    prefix = "step one; " * 40
    plans.record(store, "task", prefix + "END-A", _TOPO, "accept")
    plans.record(store, "task", prefix + "END-B", _TOPO, "reject")
    store.commit()
    gold = plans.gold_rows(store)
    assert len(gold) == 2
    assert {g["label"] for g in gold} == {0, 1}
    assert plans.summary(store)["distinct_plans"] == 2


def test_record_rejects_bad_verdict(store):
    with pytest.raises(ValueError):
        plans.record(store, "t", "p", _TOPO, "maybe")


def test_outcome_link_roundtrip(store):
    # closed-loop instrument: link an approved plan to the session that executed it
    pid = plans.record(store, "task A", "plan A", _TOPO, "accept")
    plans.record_outcome(store, pid, session_id="sess-123", note="wave done")
    store.commit()
    got = plans.outcomes(store, pid)
    assert len(got) == 1 and got[0]["session_id"] == "sess-123"


def test_record_requires_task_and_plan(store):
    with pytest.raises(ValueError):
        plans.record(store, "", "p", _TOPO, "accept")
    with pytest.raises(ValueError):
        plans.record(store, "t", "  ", _TOPO, "accept")


def test_accept_rate_is_a_counted_rate(store):
    plans.record(store, "a", "pa", _TOPO, "accept")
    plans.record(store, "b", "pb", _TOPO, "accept")
    plans.record(store, "c", "pc", _TOPO, "reject")
    store.commit()
    assert plans.accept_rate(store) == {"n": 3, "accepts": 2, "accept_rate": 0.667}


def test_topology_accepts_prepacked_json_string(store):
    # topology may arrive as a dict (MCP) or a pre-encoded JSON string — both round-trip.
    import json
    plans.record(store, "t", "p", json.dumps(_TOPO), "accept")
    store.commit()
    assert plans.latest(store)[0]["topology"]["depth"] == 3


def test_ensure_works_on_bare_connection():
    # plans.ensure must make the module self-sufficient even without a full db.init.
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    plans.record(conn, "t", "p", _TOPO, "accept")
    assert plans.gold_rows(conn)[0]["label"] == 1
