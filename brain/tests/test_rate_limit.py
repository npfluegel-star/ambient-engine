"""Per-outward-class velocity cap (sliding-window limiter). Includes explicit red-team regression tests
for the two defects an independent adversarial review found in a prior version:

  defect #1 — FAIL-OPEN ON BACKWARDS TIME: querying (now-window, now] against a `now` earlier than
              recently-recorded activity missed those records and granted past cap.
  defect #2 — TOCTOU: SELECT-COUNT then INSERT with no lock held let two concurrent callers both
              observe count < cap and both grant -> cap+1.
"""

from __future__ import annotations

import sqlite3
import threading

import pytest

from ambient.store import rate_limit


# --- basic behaviour ------------------------------------------------------------------------------------

def test_allows_up_to_cap_then_denies(store):
    for _ in range(5):
        assert rate_limit.allow(store, "wire_transfer", 100.0, 5, 60) is True
    assert rate_limit.allow(store, "wire_transfer", 100.0, 5, 60) is False
    assert rate_limit.count_in_window(store, "wire_transfer", 100.0, 60) == 5


def test_window_expiry_lets_new_actions_in(store):
    for _ in range(5):
        assert rate_limit.allow(store, "wire_transfer", 100.0, 5, 60) is True
    assert rate_limit.allow(store, "wire_transfer", 100.0, 5, 60) is False
    # true forward time past the window -> the old actions age out, room opens up again
    assert rate_limit.allow(store, "wire_transfer", 170.0, 5, 60) is True
    assert rate_limit.count_in_window(store, "wire_transfer", 170.0, 60) == 1


def test_action_classes_are_independent(store):
    for _ in range(5):
        assert rate_limit.allow(store, "wire_transfer", 100.0, 5, 60) is True
    # a DIFFERENT class has its own cap, unaffected by wire_transfer's exhausted window
    assert rate_limit.allow(store, "send_email", 100.0, 5, 60) is True
    assert rate_limit.count_in_window(store, "send_email", 100.0, 60) == 1


def test_action_class_is_case_and_whitespace_normalized(store):
    assert rate_limit.allow(store, "  Wire_Transfer  ", 100.0, 1, 60) is True
    assert rate_limit.allow(store, "wire_transfer", 100.0, 1, 60) is False  # same class, cap already spent


def test_boundary_is_half_open_on_the_left(store):
    # window is (now-window, now] — a record exactly `window` seconds old should NOT count
    assert rate_limit.allow(store, "x", 40.0, 5, 60) is True   # ts=40
    assert rate_limit.count_in_window(store, "x", 100.0, 60) == 0   # 100-60=40, exclusive lower bound
    assert rate_limit.allow(store, "x", 41.0, 5, 60) is True   # ts=41, inside (40,100]
    assert rate_limit.count_in_window(store, "x", 100.0, 60) == 1


# --- defect #1 red-team regression: fail-open on backwards time -----------------------------------------

def test_backwards_time_cannot_grant_past_true_window_defect1(store):
    """The exact repro from review: cap=5 actions recorded at now=100 (window=60). The OLD buggy code,
    called again at now=50, queried (-10, 50] — missed all five ts=100 records, saw 0 < 5, and granted a
    sixth. The real 60s window (40, 100] already holds 6 > cap 5. This must now be BLOCKED."""
    for _ in range(5):
        assert rate_limit.allow(store, "wire_transfer", 100.0, 5, 60) is True
    assert rate_limit.count_in_window(store, "wire_transfer", 100.0, 60) == 5

    granted = rate_limit.allow(store, "wire_transfer", 50.0, 5, 60)
    assert granted is False, "backwards-clock call must be DENIED, not granted"
    # nothing was recorded by the denied backwards call
    assert rate_limit.count_in_window(store, "wire_transfer", 100.0, 60) == 5


def test_repeated_backwards_calls_never_sneak_a_grant_through(store):
    for _ in range(5):
        assert rate_limit.allow(store, "wire_transfer", 100.0, 5, 60) is True
    for backwards_now in (99.9, 50.0, 10.0, 0.0, -1000.0):
        assert rate_limit.allow(store, "wire_transfer", backwards_now, 5, 60) is False
    # still exactly cap -- never crept to 6+ via any backwards call
    assert rate_limit.count_in_window(store, "wire_transfer", 100.0, 60) == 5


def test_backwards_time_never_grants_when_forward_time_would_also_deny(store):
    """A stricter formulation of the invariant: for a fixed history, granting at a backwards `now` must
    never happen when the equivalent forward-clamped decision would deny — i.e. decisions can only get
    STRICTER under clock regression, never looser."""
    for _ in range(4):
        assert rate_limit.allow(store, "y", 100.0, 5, 60) is True  # 4/5 used, ts all = 100
    # a backwards now=60 still sees the real window (40,100] holding 4 -> room for exactly one more
    assert rate_limit.allow(store, "y", 60.0, 5, 60) is True   # 5th slot granted, clamped to ts=100
    assert rate_limit.count_in_window(store, "y", 100.0, 60) == 5
    # now the cap is truly exhausted -- a further backwards call must be denied, not granted
    assert rate_limit.allow(store, "y", 30.0, 5, 60) is False
    assert rate_limit.count_in_window(store, "y", 100.0, 60) == 5


def test_out_of_order_timestamps_stay_monotonic_on_disk(store):
    """Recorded timestamps must stay monotonic per class even when callers pass now out of order, so the
    high-water-mark invariant holds across MULTIPLE backwards calls, not just the first."""
    assert rate_limit.allow(store, "z", 100.0, 10, 60) is True
    assert rate_limit.allow(store, "z", 20.0, 10, 60) is True   # backwards but under cap -> granted, clamped
    rows = store.execute("SELECT ts FROM rate_limit_actions WHERE action_class='z' ORDER BY id").fetchall()
    tss = [r[0] for r in rows]
    assert tss == sorted(tss), f"stored timestamps went non-monotonic: {tss}"


# --- defect #2 red-team regression: TOCTOU race --------------------------------------------------------

def test_no_toctou_double_grant_at_cap_boundary(tmp_path):
    """Two sequential-but-interleaving grants at the cap boundary cannot both succeed. Pre-seed 4/5 of the
    cap, then fire N concurrent racers all trying to take the LAST slot at once (barrier-synchronised, true
    OS threads + separate connections against the same file — not a snapshot trick). The old SELECT-COUNT-
    then-INSERT (no lock held between them) let multiple racers all observe count=4<5 and all grant. The
    BEGIN IMMEDIATE fix serializes them: exactly one may win."""
    db_path = str(tmp_path / "rl.db")
    seed = sqlite3.connect(db_path, timeout=5)
    seed.execute("PRAGMA busy_timeout=5000")
    rate_limit.ensure(seed)
    for _ in range(4):
        assert rate_limit.allow(seed, "wire_transfer", 1000.0, 5, 60) is True
    seed.commit()
    seed.close()

    n_racers = 8
    barrier = threading.Barrier(n_racers)
    results: list[bool] = []
    lock = threading.Lock()

    def racer():
        c = sqlite3.connect(db_path, timeout=5)
        c.execute("PRAGMA busy_timeout=5000")
        barrier.wait()  # maximise the interleave -- every racer reads/writes at once
        ok = rate_limit.allow(c, "wire_transfer", 1000.0, 5, 60)
        with lock:
            results.append(ok)
        c.close()

    threads = [threading.Thread(target=racer) for _ in range(n_racers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(results) == 1, f"exactly one racer must win the last slot, got grants={results}"

    final = sqlite3.connect(db_path)
    final_count = rate_limit.count_in_window(final, "wire_transfer", 1000.0, 60)
    final.close()
    assert final_count == 5, f"cap must never be exceeded under concurrency, got {final_count}"


def test_concurrent_racers_from_empty_never_exceed_cap(tmp_path):
    """No pre-seed: N racers all start from zero and race for a cap of 3. At most 3 may win."""
    db_path = str(tmp_path / "rl2.db")
    seed = sqlite3.connect(db_path, timeout=5)
    rate_limit.ensure(seed)
    seed.commit()
    seed.close()

    n_racers = 10
    barrier = threading.Barrier(n_racers)
    results: list[bool] = []
    lock = threading.Lock()

    def racer():
        c = sqlite3.connect(db_path, timeout=5)
        c.execute("PRAGMA busy_timeout=5000")
        barrier.wait()
        ok = rate_limit.allow(c, "payout", 500.0, 3, 60)
        with lock:
            results.append(ok)
        c.close()

    threads = [threading.Thread(target=racer) for _ in range(n_racers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(results) == 3, f"exactly cap (3) racers must win, got grants={results}"
    final = sqlite3.connect(db_path)
    assert rate_limit.count_in_window(final, "payout", 500.0, 60) == 3
    final.close()


# --- default-deny / fail-closed on bad input -------------------------------------------------------------

@pytest.mark.parametrize("bad_cap", [0, -1, -100, "nope", None, float("nan"), float("inf"), float("-inf"), object()])
def test_garbage_or_nonpositive_cap_denies(store, bad_cap):
    assert rate_limit.allow(store, "x", 100.0, bad_cap, 60) is False


@pytest.mark.parametrize("bad_window", [0, -5, -0.001, "nope", None, float("nan"), float("inf"), object()])
def test_garbage_or_nonpositive_window_denies(store, bad_window):
    assert rate_limit.allow(store, "x", 100.0, 5, bad_window) is False


@pytest.mark.parametrize("bad_now", [float("nan"), float("inf"), float("-inf"), "nope", None, object()])
def test_nonfinite_or_garbage_now_denies(store, bad_now):
    assert rate_limit.allow(store, "x", bad_now, 5, 60) is False


@pytest.mark.parametrize("bad_class", ["", "   ", None, 123, object()])
def test_empty_or_non_string_action_class_denies(store, bad_class):
    assert rate_limit.allow(store, bad_class, 100.0, 5, 60) is False


def test_bool_is_not_accepted_as_a_numeric_cap_or_window(store):
    # bool is an int subclass in Python; True/False silently becoming cap=1/0 would be a foot-gun
    assert rate_limit.allow(store, "x", 100.0, True, 60) is False
    assert rate_limit.allow(store, "x", 100.0, 5, True) is False


def test_nothing_is_recorded_on_a_denied_bad_input_call(store):
    rate_limit.allow(store, "x", 100.0, -1, 60)
    rate_limit.allow(store, "x", 100.0, 5, -1)
    rate_limit.allow(store, "", 100.0, 5, 60)
    assert rate_limit.count_in_window(store, "x", 100.0, 60) == 0


def test_count_in_window_never_raises_on_bad_input(store):
    assert rate_limit.count_in_window(store, "x", float("nan"), 60) == 0
    assert rate_limit.count_in_window(store, "x", 100.0, -1) == 0
    assert rate_limit.count_in_window(store, "", 100.0, 60) == 0
    assert rate_limit.count_in_window(store, None, 100.0, 60) == 0


def test_closed_connection_fails_closed_not_raises(store):
    store.close()
    assert rate_limit.allow(store, "x", 100.0, 5, 60) is False


def test_high_cap_and_window_still_enforced_normally(store):
    for i in range(1000):
        ok = rate_limit.allow(store, "burst", 1000.0, 1000, 3600)
        assert ok is True
    assert rate_limit.allow(store, "burst", 1000.0, 1000, 3600) is False
