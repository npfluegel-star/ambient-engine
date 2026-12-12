"""Pillar 5 — the unified versioned capability archive: one searchable, six-axis-provenance, versioned catalog
of tools/agents/skills/dead-ends. Versioning is append-only (lineage for replay/drift audit); an unchanged
re-register is idempotent; every entry must carry all six provenance axes with valid values."""

import sqlite3

import pytest

from ambient.store import capability, deadends

AXES = {"authority": "orchestrator", "scope": "repo", "mutability": "mutating",
        "provenance": "human", "recoverability": "reversible", "actionability": "actionable"}


def test_register_and_latest(store):
    r = capability.register(store, "auto_triage", "tool", "engine/triage.py", "v1 body", AXES)
    assert r["version"] == 1 and r["recoverability"] == "reversible"
    assert capability.latest(store, "auto_triage")["version"] == 1


def test_unchanged_reregister_is_idempotent(store):
    capability.register(store, "auto_triage", "tool", "engine/triage.py", "same", AXES)
    capability.register(store, "auto_triage", "tool", "engine/triage.py", "same", AXES)
    assert len(capability.history(store, "auto_triage")) == 1     # no new version for identical content


def test_changed_content_appends_a_version(store):
    capability.register(store, "auto_triage", "tool", "engine/triage.py", "v1", AXES)
    capability.register(store, "auto_triage", "tool", "engine/triage.py", "v2 changed", AXES)
    hist = capability.history(store, "auto_triage")
    assert [h["version"] for h in hist] == [1, 2] and hist[-1]["content_hash"] != hist[0]["content_hash"]


def test_all_six_axes_required(store):
    for missing in capability.AXES:
        bad = {k: v for k, v in AXES.items() if k != missing}
        with pytest.raises(ValueError):
            capability.register(store, "x", "tool", "r", "c", bad)


def test_invalid_axis_value_rejected(store):
    with pytest.raises(ValueError):
        capability.register(store, "x", "tool", "r", "c", {**AXES, "recoverability": "totally_safe"})


def test_invalid_kind_rejected(store):
    with pytest.raises(ValueError):
        capability.register(store, "x", "gadget", "r", "c", AXES)


def test_search_by_kind_and_axis(store):
    capability.register(store, "send_report", "tool", "t.py", "c",
                        {**AXES, "recoverability": "irreversible", "actionability": "actionable"})
    capability.register(store, "reviewer", "agent", "a.md", "c", {**AXES, "mutability": "read_only"})
    assert {r["name"] for r in capability.search(store, kind="tool")} == {"send_report"}
    assert {r["name"] for r in capability.search(store, recoverability="irreversible")} == {"send_report"}
    assert {r["name"] for r in capability.search(store, mutability="read_only")} == {"reviewer"}


def test_concurrent_register_does_not_crash_or_drop(tmp_path):
    # REGRESSION (evaluator 0.85): N agents registering the SAME name concurrently raced on read-then-write version
    # computation → UNIQUE(name,version) IntegrityError dropped writes. Verified: the OLD read-then-write body fails
    # ~every threaded run; the atomic-version + retry fix survives. True concurrency (threads + barrier), not a
    # snapshot trick — a race test that can't actually crash the old code would prove nothing.
    db = str(tmp_path / "cap.db")
    c0 = sqlite3.connect(db); c0.execute("PRAGMA journal_mode=WAL"); capability.ensure(c0); c0.commit(); c0.close()

    import threading
    N = 8
    barrier = threading.Barrier(N)
    errors: list[str] = []

    def worker(i: int):
        c = sqlite3.connect(db, timeout=5); c.execute("PRAGMA busy_timeout=5000")
        barrier.wait()                                # all fire at once → maximise the interleave
        try:
            capability.register(c, "shared_tool", "tool", "t.py", f"content-{i}", AXES); c.commit()
        except Exception as e:                        # noqa: BLE001 — any failure is a dropped write
            errors.append(type(e).__name__)
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(N)]
    for t in threads: t.start()
    for t in threads: t.join()

    assert errors == []                               # no writer crashed / was dropped
    versions = [h["version"] for h in capability.history(sqlite3.connect(db), "shared_tool")]
    assert versions == list(range(1, N + 1))          # contiguous, unique 1..N — every writer got its own slot


def test_dead_ends_are_unified_in(store):
    deadends.record(store, {"task_signature": "parse the pdf", "approach": "regex on binary",
                            "why_failed": "PDFs aren't text; fundamentally wrong tool",
                            "fundamental": 1, "source": "manual"})
    store.commit()
    added = capability.sync_dead_ends(store)
    assert added == 1
    des = capability.search(store, kind="dead_end")
    assert len(des) == 1 and des[0]["actionability"] == "informational"
    assert capability.sync_dead_ends(store) == 0                 # idempotent second run
