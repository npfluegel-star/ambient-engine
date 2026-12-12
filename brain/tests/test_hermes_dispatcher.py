"""Tests for the Ambient->Hermes dispatch seam (Round-5 fixes).

Covers the five untested paths the Round-2 fixes shipped: the `--` argv guard,
the P0 ambient-worker wiring, the enable-edge / interval re-arm timer (P1/P2),
the per-catch circuit breaker (P3/FP4), the durable orphan record (FP1), the
dispatch_failed status (P3a), and the targeted config write (P4).
"""

from __future__ import annotations

from datetime import timedelta

from ambient import config
from ambient.config import Settings, update_field
from ambient.engine import learn
from ambient.hermes import client, dispatcher
from ambient.store.queries import iso_z, utc_now


def _seed_catch(store, cid, trigger="follow_up", status="new", headline="Do the thing",
                created=None):
    store.execute(
        "INSERT INTO catches (catch_id, trigger, status, headline, payload, dedup_key, "
        "created_at) VALUES (?,?,?,?,?,?,?)",
        (cid, trigger, status, headline, "{}", cid, created or iso_z(utc_now())))


# --- FP1-injection / P0 flags: client argv shape -----------------------------

def test_kanban_create_terminates_options_and_passes_p0_flags(monkeypatch):
    """A title beginning with '--' must land AFTER the '--' separator (never read
    as a flag), and P0's assignee/initial-status/max-runtime must be emitted."""
    seen = {}

    class FakeProc:
        returncode = 0
        stdout = '{"id": "T1"}'
        stderr = ""

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return FakeProc()

    monkeypatch.setattr(client.subprocess, "run", fake_run)

    res = client.kanban_create(
        title="--body injected",
        body="[Ambient] real body",
        assignee="ambient-worker",
        initial_status="blocked",
        max_runtime="5m",
    )
    assert res == {"ok": True, "task_id": "T1", "error": None}

    cmd = seen["cmd"]
    # The malicious title is the LAST token, right after a bare "--".
    assert cmd[-1] == "--body injected"
    assert cmd[-2] == "--"
    # It never appears as an option earlier in the argv.
    assert "--body injected" not in cmd[:-1]
    # P0 flags are present and carry the ambient-worker isolation.
    assert cmd[cmd.index("--assignee") + 1] == "ambient-worker"
    assert cmd[cmd.index("--initial-status") + 1] == "blocked"
    assert cmd[cmd.index("--max-runtime") + 1] == "5m"


# --- P0 wiring: dispatch routes to the locked-down ambient-worker profile -----

def test_dispatch_pending_routes_to_ambient_worker_blocked(store, monkeypatch):
    _seed_catch(store, "c1", trigger="follow_up")
    calls = []

    def fake_create(**kwargs):
        calls.append(kwargs)
        return {"ok": True, "task_id": "T1", "error": None}

    monkeypatch.setattr(dispatcher.hermes_client, "kanban_create", fake_create)

    results = dispatcher.dispatch_pending(store, limit=10)
    assert len(results) == 1 and results[0]["ok"]
    kw = calls[0]
    assert kw["assignee"] == "ambient-worker"
    assert kw["initial_status"] == "blocked"
    assert kw["max_runtime"] == "5m"
    # Success -> status 'dispatched'.
    row = store.execute(
        "SELECT status FROM catches WHERE catch_id='c1'").fetchone()
    assert row["status"] == "dispatched"


# --- P3a: a failed dispatch is marked dispatch_failed, NOT left 'new' ---------

def test_failed_dispatch_marks_dispatch_failed_and_is_not_expired(store, monkeypatch):
    old = iso_z(utc_now() - timedelta(hours=8))  # older than EXPIRE_HOURS
    _seed_catch(store, "cfail", trigger="follow_up", created=old)

    monkeypatch.setattr(dispatcher.hermes_client, "kanban_create",
                        lambda **kw: {"ok": False, "task_id": None, "error": "boom"})

    dispatcher.dispatch_pending(store, limit=10)
    row = store.execute(
        "SELECT status FROM catches WHERE catch_id='cfail'").fetchone()
    assert row["status"] == "dispatch_failed"

    # expire_catches must NOT flip dispatch_failed to 'ignored' (flywheel guard).
    learn.expire_catches(store)
    row = store.execute(
        "SELECT status FROM catches WHERE catch_id='cfail'").fetchone()
    assert row["status"] == "dispatch_failed"


def test_dispatch_retries_previously_failed_catches(store, monkeypatch):
    """A recovered hermes should re-pick a 'dispatch_failed' catch."""
    _seed_catch(store, "cretry", trigger="follow_up", status="dispatch_failed")
    monkeypatch.setattr(dispatcher.hermes_client, "kanban_create",
                        lambda **kw: {"ok": True, "task_id": "T2", "error": None})

    results = dispatcher.dispatch_pending(store, limit=10)
    assert [r["catch_id"] for r in results] == ["cretry"]
    row = store.execute(
        "SELECT status FROM catches WHERE catch_id='cretry'").fetchone()
    assert row["status"] == "dispatched"


# --- FP1: orphaned dispatch is recorded DURABLY (not a no-op UPDATE) ----------

def test_orphan_is_recorded_in_audit_when_catch_row_vanishes(store, monkeypatch):
    _seed_catch(store, "cghost", trigger="follow_up")
    monkeypatch.setattr(dispatcher.hermes_client, "kanban_create",
                        lambda **kw: {"ok": True, "task_id": "T9", "error": None})
    # Simulate the catch row being gone by the time we record the outcome.
    monkeypatch.setattr(dispatcher.catches_store, "set_status",
                        lambda *a, **k: False)

    results = dispatcher.dispatch_pending(store, limit=10)
    assert results[0]["orphaned"] is True

    row = store.execute(
        "SELECT tool, summary FROM mcp_audit WHERE tool='hermes_orphan'").fetchone()
    assert row is not None
    assert "T9" in row["summary"] and "cghost" in row["summary"]


# --- P1/P2: enable-edge + interval re-arm (rearm_next_hermes) -----------------

def test_rearm_on_enable_edge_waits_one_interval():
    now = 1000.0
    stale = 60.0  # a deadline frozen in the past while dispatch was off
    out = dispatcher.rearm_next_hermes(
        now, stale, was_enabled=False, enabled=True,
        prev_interval=60, interval=60)
    assert out == now + 60  # armed one interval out, NOT the past 'stale' value


def test_rearm_no_change_when_steady_enabled():
    now = 1000.0
    deadline = 1030.0
    out = dispatcher.rearm_next_hermes(
        now, deadline, was_enabled=True, enabled=True,
        prev_interval=60, interval=60)
    assert out == deadline  # untouched — must not push the deadline forever


def test_rearm_on_interval_change_rearms_relative_to_now():
    now = 5000.0
    stale = 60.0
    out = dispatcher.rearm_next_hermes(
        now, stale, was_enabled=True, enabled=True,
        prev_interval=60, interval=30)
    assert out == now + 30  # re-armed cleanly, not the past deadline


def test_rearm_disabled_is_noop():
    out = dispatcher.rearm_next_hermes(
        1000.0, 42.0, was_enabled=True, enabled=False,
        prev_interval=60, interval=60)
    assert out == 42.0


# --- FP6: pause->resume must re-arm one interval out (no backlog flush) --------

def test_rearm_on_resume_edge_waits_one_interval():
    """A pause longer than one interval leaves next_hermes in the past. On resume
    the deadline must re-arm one interval out, NOT fire immediately and flush the
    backlog that accrued while paused."""
    now = 9000.0
    stale = 100.0  # deadline that fell into the past during the pause
    out = dispatcher.rearm_next_hermes(
        now, stale, was_enabled=True, enabled=True,
        prev_interval=60, interval=60,
        was_paused=True, paused=False)
    assert out == now + 60


def test_rearm_pause_freezes_deadline():
    """Going paused is an active->inactive edge: leave the deadline untouched
    (it's frozen; the resume edge re-arms it)."""
    now = 9000.0
    deadline = 9030.0
    out = dispatcher.rearm_next_hermes(
        now, deadline, was_enabled=True, enabled=True,
        prev_interval=60, interval=60,
        was_paused=False, paused=True)
    assert out == deadline


def test_rearm_paused_ignores_interval_change():
    """While paused, dispatch is inactive — an interval change must NOT re-arm
    (that would move a deadline the resume edge is about to reset anyway)."""
    out = dispatcher.rearm_next_hermes(
        5000.0, 50.0, was_enabled=True, enabled=True,
        prev_interval=60, interval=30,
        was_paused=True, paused=True)
    assert out == 50.0


def test_rearm_steady_active_unpaused_is_noop():
    """Enabled + not paused + no change: the deadline is untouched (no forward
    creep), even with the pause params threaded through."""
    out = dispatcher.rearm_next_hermes(
        1000.0, 1030.0, was_enabled=True, enabled=True,
        prev_interval=60, interval=60,
        was_paused=False, paused=False)
    assert out == 1030.0


# --- P3/FP4: per-catch failure counting resets only on a fully clean sweep ----

def test_count_failures_increments_per_failed_catch():
    dispatched = [{"ok": True}, {"ok": False}, {"ok": False}]
    assert dispatcher.count_failures(0, dispatched) == 2  # +2 failures, not reset


def test_count_failures_resets_only_on_full_success():
    assert dispatcher.count_failures(3, [{"ok": True}, {"ok": True}]) == 0


def test_count_failures_empty_sweep_is_noop():
    assert dispatcher.count_failures(4, []) == 4  # idle queue: neither reset nor bump


def test_count_failures_trips_after_n_consecutive_degraded_sweeps():
    """A degraded hermes landing 1 and failing 1 each sweep must still trip."""
    failures = 0
    for _ in range(5):
        failures = dispatcher.count_failures(
            failures, [{"ok": True}, {"ok": False}])
    assert failures >= 5  # breaker (HERMES_MAX_FAILURES=5) would fire


# --- P3c: breaker trip is surfaced via a status file --------------------------

def test_breaker_status_file_roundtrip(store):
    assert dispatcher.breaker_status() == {"tripped": False}
    dispatcher.record_breaker_trip("5 consecutive dispatch failures")
    st = dispatcher.breaker_status()
    assert st["tripped"] is True
    assert st["reason"] == "5 consecutive dispatch failures"
    assert "at" in st
    dispatcher.clear_breaker_trip()
    assert dispatcher.breaker_status() == {"tripped": False}


# --- P4: targeted config write doesn't clobber a concurrent edit --------------

def test_update_field_preserves_concurrent_edits(store):
    # Persist a baseline config with several non-default fields set.
    s = Settings.load()
    s.hermes_dispatch = True
    s.hermes_dispatch_interval = 120
    s.save()

    # Simulate a CONCURRENT edit landing between the loop's load and its write:
    # The user pauses capture. The breaker then flips only hermes_dispatch.
    concurrent = Settings.load()
    concurrent.paused = True
    concurrent.save()

    update_field("hermes_dispatch", False)

    reread = Settings.load()
    assert reread.hermes_dispatch is False       # breaker's change applied
    assert reread.paused is True                 # concurrent --pause NOT clobbered
    assert reread.hermes_dispatch_interval == 120  # other fields intact


def test_update_field_survives_missing_config(store, monkeypatch):
    # No config on disk yet -> falls back to defaults, still persists the change.
    config.paths().config_path.unlink(missing_ok=True)
    update_field("hermes_dispatch", False)
    assert Settings.load().hermes_dispatch is False


# --- P3c robustness: a corrupt/foreign breaker file must read as healthy -------

def test_breaker_status_coerces_non_dict_json(store):
    """If something other than record_breaker_trip writes the file (valid JSON but
    not an object — a list/null/number), breaker_status must not leak it through:
    /hermes-health is typed dict and the menubar indexes ['tripped']."""
    dispatcher._breaker_path().write_text("[1, 2, 3]")
    assert dispatcher.breaker_status() == {"tripped": False}
    dispatcher._breaker_path().write_text("null")
    assert dispatcher.breaker_status() == {"tripped": False}


def test_breaker_status_survives_corrupt_json(store):
    """Truncated / garbage bytes (half-written or clobbered file) read as healthy
    rather than raising through the endpoint."""
    dispatcher._breaker_path().write_text('{"tripped": tru')  # truncated
    assert dispatcher.breaker_status() == {"tripped": False}


# --- Interval clamp: a hand-edited out-of-range interval must not fire-every-tick

def test_load_clamps_nonpositive_interval(store):
    """MIN_HERMES_INTERVAL guards a hand-edited config.json — an interval <= 0
    would park next_hermes at/behind `now` forever and flush the backlog every
    tick. load() must clamp on read (the CLI clamps only on write)."""
    cfg = config.paths().config_path
    for bad in (0, -30):
        cfg.write_text('{"hermes_dispatch_interval": %d}' % bad)
        assert Settings.load().hermes_dispatch_interval == config.MIN_HERMES_INTERVAL
