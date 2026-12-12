"""Phase 0 of the Autonomous Loop — the two HARD safety prerequisites. The budget breaker must HALT (not escalate)
on any cap breach and FAIL-CLOSED when it can't confirm safety; the loop-health guard must stop non-termination +
thrash. Nothing downstream (the driver) may be built until these are proven."""

from datetime import datetime, timedelta, timezone

import pytest

from ambient.engine import budget, checkpoint, loop_health
from ambient.store import brace as brace_store, checkpoint_ledger


# --- budget breaker ---------------------------------------------------------------------------------
def _brace(store, run_id="r1", **thresholds):
    brace_store.set_brace(store, run_id, "improve the thing", thresholds=thresholds or None)


def test_two_tier_hard_caps_are_above_the_escalate_caps(store):
    # the breaker HALTS well after checkpoint's scope axis ESCALATES — nag first, halt last
    assert budget.DEFAULT_FILES_CAP > checkpoint.SCOPE_FILES_CAP
    assert budget.DEFAULT_ACTIONS_CAP > checkpoint.SCOPE_ACTIONS_CAP
    assert budget.DEFAULT_TOKENS_CAP > checkpoint.SCOPE_TOKENS_CAP


def test_fresh_run_is_not_exhausted(store):
    _brace(store)
    r = budget.budget_exhausted(store, "r1")
    assert r["exhausted"] is False and r["breaches"] == []


def test_token_cap_HALTS_not_escalates(store):
    _brace(store, halt_tokens_cap=100_000)
    budget.charge(store, "r1", tokens=99_000)
    assert budget.budget_exhausted(store, "r1")["exhausted"] is False
    budget.charge(store, "r1", tokens=2_000)                     # crosses 100k
    r = budget.budget_exhausted(store, "r1")
    assert r["exhausted"] is True and any("tokens" in b for b in r["breaches"])


def test_dollar_cap_independent_of_token_count(store):
    # high token cap, low $ cap → the $ breaker trips on its own
    _brace(store, halt_tokens_cap=10_000_000_000, halt_usd_cap=1.0)
    need = int(1.0 / budget.USD_PER_1K_TOKENS * 1000) + 5000
    budget.charge(store, "r1", tokens=need)
    r = budget.budget_exhausted(store, "r1")
    assert r["exhausted"] is True and any("$" in b for b in r["breaches"])


def test_files_and_actions_caps(store):
    _brace(store, halt_files_cap=5, halt_actions_cap=10)
    budget.charge(store, "r1", files=5)
    assert budget.budget_exhausted(store, "r1")["exhausted"] is True
    _brace(store, "r2", halt_actions_cap=3)
    budget.charge(store, "r2", actions=3)
    assert budget.budget_exhausted(store, "r2")["exhausted"] is True


def test_garbage_cap_falls_back_to_default_never_becomes_permissive(store):
    # a negative/str cap must NOT read as 0 (always-exhausted) NOR as infinite (never-exhausted) — it uses the default
    _brace(store, halt_tokens_cap=-1)
    budget.charge(store, "r1", tokens=100_000)                  # well under the 5M default
    assert budget.budget_exhausted(store, "r1")["exhausted"] is False
    _brace(store, "r2", halt_tokens_cap="lots")
    assert budget.caps(store, "r2")["tokens"] == budget.DEFAULT_TOKENS_CAP


def test_wall_clock_cap(store):
    _brace(store, wall_clock_secs=3600)                          # 1h
    b = brace_store.get(store, "r1")
    start = datetime.fromisoformat(str(b["created_at"]).replace("Z", "+00:00")).replace(tzinfo=timezone.utc)
    later = start + timedelta(seconds=3700)
    r = budget.budget_exhausted(store, "r1", now=later)
    assert r["exhausted"] is True and any("wall_clock" in b for b in r["breaches"])


def test_breaker_fails_closed_when_spend_cannot_be_read(store, monkeypatch):
    _brace(store)
    monkeypatch.setattr(checkpoint_ledger, "get_budget",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db gone")))
    r = budget.budget_exhausted(store, "r1")
    assert r["exhausted"] is True and "fail-closed" in r["breaches"][0]


# --- loop-health guard ------------------------------------------------------------------------------
def test_under_limits_no_halt(store):
    assert loop_health.should_halt(5, ["build X", "refactor Y"])["halt"] is False


def test_max_iterations_halts(store):
    r = loop_health.should_halt(loop_health.DEFAULT_MAX_ITERATIONS, [])
    assert r["halt"] is True and "max iterations" in r["reason"]


def test_thrash_halts_on_near_identical_failed_attempts(store):
    atts = ["fix the parser boundary regex",
            "fix the parser boundary regex again",
            "fix the parser boundary regex once more"]
    assert loop_health.is_thrashing(atts) is True
    assert loop_health.should_halt(4, atts)["halt"] is True


def test_distinct_attempts_do_not_thrash(store):
    atts = ["add the work-item store", "wire the budget breaker", "build the driver skill"]
    assert loop_health.is_thrashing(atts) is False
    assert loop_health.should_halt(4, atts)["halt"] is False


def test_negative_iterations_fail_closed(store):
    assert loop_health.should_halt(-1, [])["halt"] is True


# --- REGRESSION: cub-critic fail-opens on the Phase-0 breaker (all must now fail CLOSED) -------------
def test_huge_but_finite_cap_is_rejected_not_permissive(store):
    # audit #1: a 40-digit cap used to become 1e40 and silently disable the breaker
    _brace(store, halt_tokens_cap="9" * 40, halt_files_cap="9" * 40,
           halt_actions_cap="9" * 40, halt_usd_cap="9" * 40)
    c = budget.caps(store, "r1")
    assert c["tokens"] == budget.DEFAULT_TOKENS_CAP and c["files"] == budget.DEFAULT_FILES_CAP
    budget.charge(store, "r1", files=100_000, actions=100_000, tokens=500_000_000)
    assert budget.budget_exhausted(store, "r1")["exhausted"] is True


def test_cap_at_the_max_multiple_boundary(store):
    # exactly MAX_CAP_MULTIPLE× default is allowed; just over → default
    ok = budget.DEFAULT_TOKENS_CAP * budget.MAX_CAP_MULTIPLE
    _brace(store, halt_tokens_cap=ok)
    assert budget.caps(store, "r1")["tokens"] == ok
    _brace(store, "r2", halt_tokens_cap=ok + 1)
    assert budget.caps(store, "r2")["tokens"] == budget.DEFAULT_TOKENS_CAP


def test_corrupt_created_at_fails_closed_on_wallclock(store):
    # audit #2: an unparseable brace timestamp used to silently drop the wall-clock cap
    _brace(store, "r2", wall_clock_secs=5)
    store.execute("UPDATE brace SET created_at='not-a-real-timestamp' WHERE run_id='r2'")
    store.commit()
    r = budget.budget_exhausted(store, "r2")
    assert r["exhausted"] is True and "fail-closed" in r["breaches"][0]


def test_zero_or_negative_usd_rate_does_not_disable_dollar_cap(monkeypatch):
    monkeypatch.setenv("AMBIENT_USD_PER_1K_TOKENS", "0")
    assert budget._positive_rate() == budget._DEFAULT_USD_RATE
    monkeypatch.setenv("AMBIENT_USD_PER_1K_TOKENS", "-5")
    assert budget._positive_rate() == budget._DEFAULT_USD_RATE
    monkeypatch.setenv("AMBIENT_USD_PER_1K_TOKENS", "garbage")
    assert budget._positive_rate() == budget._DEFAULT_USD_RATE


def test_bool_cap_falls_back_to_default(store):
    _brace(store, halt_tokens_cap=True)             # True==1 would be an absurd 1-token cap
    assert budget.caps(store, "r1")["tokens"] == budget.DEFAULT_TOKENS_CAP


def test_negative_ledger_delta_cannot_erase_spend(store):
    _brace(store, halt_tokens_cap=1_000_000)
    checkpoint_ledger.bump(store, "r1", tokens=2_000_000)
    assert budget.budget_exhausted(store, "r1")["exhausted"] is True
    checkpoint_ledger.bump(store, "r1", tokens=-2_000_000)      # attempt to erase
    assert checkpoint_ledger.get_budget(store, "r1")["tokens"] == 2_000_000   # clamped, not erased
    assert budget.budget_exhausted(store, "r1")["exhausted"] is True


def test_thrash_catches_alternating_evasion(store):
    # audit #3: A, filler, A, filler, A — non-consecutive but clearly flogging the same approach
    atts = ["fix the null pointer in the parser", "unrelated timeout tweak one",
            "fix the null pointer in the parser", "unrelated timeout tweak two",
            "fix the null pointer in the parser"]
    assert loop_health.is_thrashing(atts) is True


def test_small_negative_float_iterations_fail_closed(store):
    # audit #6: int(-0.5)==0 used to bypass the negative guard
    assert loop_health.should_halt(-0.5, [])["halt"] is True


# --- REGRESSION: re-verify pass (future timestamp + stopword thrash + garbage delta) -----------------
def test_future_created_at_fails_closed(store):
    # re-verify #new: a created_at far in the future (clock anomaly) must fail closed, not clamp elapsed to 0
    _brace(store, "r2", wall_clock_secs=10)
    b = brace_store.get(store, "r2")
    from datetime import datetime, timezone
    future = datetime.fromisoformat(str(b["created_at"]).replace("Z", "+00:00")).replace(tzinfo=timezone.utc)
    store.execute("UPDATE brace SET created_at=? WHERE run_id='r2'",
                  ((future.replace(year=future.year + 1)).isoformat(),))
    store.commit()
    r = budget.budget_exhausted(store, "r2")
    assert r["exhausted"] is True and "fail-closed" in r["breaches"][0]


def test_minor_clock_skew_within_tolerance_does_not_false_halt(store):
    # a start a few seconds ahead of `now` (jitter) must NOT halt — only a MEANINGFUL future anomaly does
    _brace(store, wall_clock_secs=3600)
    b = brace_store.get(store, "r1")
    from datetime import datetime, timezone, timedelta
    start = datetime.fromisoformat(str(b["created_at"]).replace("Z", "+00:00")).replace(tzinfo=timezone.utc)
    slightly_behind = start - timedelta(seconds=30)      # now is 30s before start (< 300s tolerance)
    r = budget.budget_exhausted(store, "r1", now=slightly_behind)
    assert r["exhausted"] is False


def test_thrash_no_false_positive_on_stopword_sharing_distinct_work(store):
    # re-verify minor: 3 substantively-different attempts that share only stopwords must NOT read as thrash
    atts = ["fix the parser boundary", "add the retention purge", "update the embed queue"]
    assert loop_health.is_thrashing(atts) is False


def test_bump_coerces_garbage_delta_without_crashing(store):
    _brace(store)
    checkpoint_ledger.bump(store, "r1", tokens=None, files="x", actions=[1])   # must not raise
    assert checkpoint_ledger.get_budget(store, "r1") == {"files": 0, "actions": 0, "tokens": 0}
