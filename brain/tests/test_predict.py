"""Time-anchored digest triggers. v2 removed the reactive/anticipatory noise
(routine, dropped_thread) and renamed briefing -> daily_briefing; what survives
here is the once-per-day briefing (see also test_triggers.py)."""

from datetime import timedelta

from ambient.engine import triggers
from ambient.ingest.normalize import normalize
from ambient.store import catches, entities, events
from ambient.store.queries import iso_z, utc_now


def _ev(i, ts, dwell=4, title="Acme Corp deck"):
    return normalize({
        "id": f"0190a1b2-c3d4-7e5f-8a9b-0000000006{i:02d}",
        "ts": ts, "type": "focus_switch", "app": "com.apple.Keynote",
        "app_name": "Keynote", "window_title": title, "dwell_seconds": dwell,
    })


def _acme(conn):
    return entities.get_or_create(conn, "Acme Corp", "company")


def test_daily_briefing_fires_once_per_day(store, monkeypatch):
    monkeypatch.setattr(triggers, "BRIEFING_HOUR", 0)  # fire regardless of hour
    now = utc_now()
    events.insert_event(store, _ev(1, iso_z(now)))  # active today

    fired = triggers.scan_daily_briefing(store, now)
    assert len(fired) == 1
    import json
    row = catches.list_by_status(store, "new")[0]
    assert row["trigger"] == "daily_briefing"
    payload = json.loads(row["payload"])
    assert "meetings_today" in payload and "open_threads" in payload
    assert payload["entity"] is None
    # Once per day.
    assert triggers.scan_daily_briefing(store, now) == []


def test_daily_briefing_skips_before_morning_hour(store, monkeypatch):
    monkeypatch.setattr(triggers, "BRIEFING_HOUR", 25)  # never reached
    now = utc_now()
    events.insert_event(store, _ev(1, iso_z(now)))
    assert triggers.scan_daily_briefing(store, now) == []


def test_daily_briefing_skips_when_inactive_today(store, monkeypatch):
    monkeypatch.setattr(triggers, "BRIEFING_HOUR", 0)
    now = utc_now()
    # Only stale activity (days old) -> not active today -> nothing to brief.
    events.insert_event(store, _ev(1, iso_z(now - timedelta(days=3))))
    assert triggers.scan_daily_briefing(store, now) == []
