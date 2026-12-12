"""Autopilot — periodic self-firing maintenance: unify dead-ends, learn per-class trust from the real autonomy_log,
summarise what's queued. Idempotent + fail-open (must never disturb the daemon)."""

from ambient.engine import autopilot
from ambient.store import action_trust, capability, deadends


def _log(store, action, undone=0, age_days=2):
    # insert an autonomy_log row aged into the past so it's 'matured'
    store.execute(
        "INSERT INTO autonomy_log (ts, rung, catch_id, action, undone) "
        "VALUES (strftime('%Y-%m-%dT%H:%M:%fZ','now', ?), 1, 'c1', ?, ?)",
        (f"-{age_days} days", action, undone))
    store.commit()


def test_dead_ends_unified_into_archive(store):
    deadends.record(store, {"task_signature": "t", "approach": "a", "why_failed": "fundamental",
                            "fundamental": 1, "source": "manual"})
    store.commit()
    out = autopilot.maintain(store)
    assert out["dead_ends_synced"] == 1
    assert len(capability.search(store, kind="dead_end")) == 1


def test_matured_autonomy_action_becomes_approved_trust(store):
    _log(store, "prioritize", undone=0, age_days=2)
    out = autopilot.maintain(store)
    assert out["outcomes_reconciled"] == 1
    s = action_trust.stats(store, "prioritize")
    assert s["approved"] == 1 and s["undone"] == 0


def test_undone_action_records_undo(store):
    _log(store, "dismiss", undone=1, age_days=2)
    autopilot.maintain(store)
    assert action_trust.stats(store, "dismiss")["undone"] == 1


def test_fresh_action_is_not_yet_counted(store):
    _log(store, "prestage", undone=0, age_days=0)         # inside the stabilisation window
    assert autopilot.maintain(store)["outcomes_reconciled"] == 0


def test_reconcile_is_idempotent(store):
    _log(store, "prioritize", undone=0, age_days=2)
    autopilot.maintain(store)
    assert autopilot.maintain(store)["outcomes_reconciled"] == 0   # watermark prevents double-count
    assert action_trust.stats(store, "prioritize")["approved"] == 1


def test_no_double_count_when_a_tick_is_interrupted_mid_batch(store, monkeypatch):
    # REGRESSION (evaluator 0.9): record_outcome committed per-row but the watermark advanced only after the whole
    # loop, so a mid-batch failure (SQLITE_BUSY / deploy kill) left row 1 committed with no watermark → the next
    # tick re-counted it. Now each row's outcome + watermark commit atomically, so an interrupted tick can't inflate.
    _log(store, "prioritize", undone=0, age_days=2)      # id 1
    _log(store, "prioritize", undone=0, age_days=2)      # id 2
    from ambient.store import action_trust
    real = action_trust.record_outcome
    calls = {"n": 0}

    def flaky(conn, cls, outcome, **kw):
        calls["n"] += 1
        if calls["n"] == 2:                              # blow up on the 2nd row, AFTER the 1st is committed
            raise __import__("sqlite3").OperationalError("database is locked")
        return real(conn, cls, outcome, **kw)

    monkeypatch.setattr(action_trust, "record_outcome", flaky)
    autopilot.maintain(store)                            # tick 1 — interrupted after row 1
    monkeypatch.setattr(action_trust, "record_outcome", real)
    autopilot.maintain(store)                            # tick 2 — resumes
    assert action_trust.stats(store, "prioritize")["approved"] == 2   # exactly 2 real events, never 3


def test_maintain_never_raises_on_empty_db(store):
    out = autopilot.maintain(store)                       # no dead_ends, no autonomy_log rows
    assert "queued" in out and isinstance(out["dead_ends_synced"], int)
