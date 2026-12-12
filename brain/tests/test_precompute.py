"""Nightly batch precompute: run the big model on AC power and cache the day's
expensive outputs in `meta`; scans consume the cache, falling back to live if absent."""

from datetime import datetime, timezone

from ambient.engine import precompute
from ambient.llm import ollama_client

NOW = datetime(2026, 6, 29, 9, 0, tzinfo=timezone.utc)


def test_precompute_writes_cache_with_big_model(store, monkeypatch):
    calls = {}

    def fake_reason(prompt, tier="small", **k):
        calls["tier"] = tier
        return "Your day: 3 meetings, deep-work morning, close the report thread."

    monkeypatch.setattr(ollama_client, "reason", fake_reason)
    data = precompute.precompute_day(store, NOW)
    assert calls["tier"] == "big"                       # overnight → big model
    assert "briefing_narrative" in data
    # round-trips through the meta cache
    got = precompute.get_for(store, NOW.astimezone().date().isoformat())
    assert got["briefing_narrative"] == data["briefing_narrative"]


def test_get_for_missing_is_empty(store):
    assert precompute.get_for(store, "2099-01-01") == {}


def test_precompute_safe_when_model_down(store, monkeypatch):
    monkeypatch.setattr(ollama_client, "reason", lambda *a, **k: None)
    data = precompute.precompute_day(store, NOW)        # no narrative, no crash
    assert "briefing_narrative" not in data


MON = datetime(2026, 1, 5, 18, 0, tzinfo=timezone.utc)   # a Monday (local stays Mon midday)
TUE = datetime(2026, 1, 6, 18, 0, tzinfo=timezone.utc)   # a Tuesday


def test_weekly_narrative_on_monday(store, monkeypatch):
    from ambient.engine import weekly
    monkeypatch.setattr(weekly, "weekly_summary", lambda *a, **k: {
        "active_hours": 40, "deepwork_hours": 12, "meeting_hours": 8,
        "avg_deepwork_minutes": 144, "longest_block_minutes": 210, "thrash_count": 3,
        "time_by_category_pct": {"dealflow": 50}})
    monkeypatch.setattr(ollama_client, "reason", lambda *a, **k: "Solid week; protect mornings.")
    data = precompute.precompute_day(store, MON)
    assert data.get("weekly_narrative") == "Solid week; protect mornings."


def test_weekly_narrative_skipped_off_monday(store, monkeypatch):
    monkeypatch.setattr(ollama_client, "reason", lambda *a, **k: "x")
    data = precompute.precompute_day(store, TUE)
    assert "weekly_narrative" not in data


def test_big_model_distill_task_is_datestamped(store, monkeypatch):
    """Date-stamp fix: each night's briefing accrues a distinct distill pair instead
    of being dropped by UNIQUE(task, source)."""
    from ambient.store import distill
    monkeypatch.setattr(ollama_client, "reason", lambda *a, **k: "a narrative")
    precompute.precompute_day(store, TUE)
    precompute.precompute_day(store, datetime(2026, 1, 7, 18, 0, tzinfo=timezone.utc))
    briefing = [r for r in distill.all_pairs(store)
                if r["task"].startswith("morning briefing narrative")]
    assert len(briefing) == 2
