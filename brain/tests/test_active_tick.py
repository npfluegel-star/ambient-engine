from datetime import timedelta

from ambient.engine import daily_stats
from ambient.engine.daily_stats import today_local
from ambient.ingest.normalize import normalize
from ambient.store import events
from ambient.store.queries import iso_z, utc_now


def test_normalize_accepts_active_tick():
    ev = normalize({
        "id": "0190a1b2-c3d4-7e5f-8a9b-000000000fff",
        "ts": "2026-06-25T10:00:00Z", "type": "active_tick",
        "app": "com.apple.Terminal", "app_name": "Terminal"})
    assert ev["type"] == "active_tick"
    assert ev["app_name"] == "Terminal"


def test_active_tick_counts_as_engaged_time(store):
    now = utc_now()
    base = now - timedelta(minutes=20)
    # ONLY heartbeat ticks (no focus/keystroke/screen) — a static-but-active read.
    for i in range(11):
        events.insert_event(store, normalize({
            "id": f"0190a1b2-c3d4-7e5f-8a9b-{i:012d}",
            "ts": iso_z(base + timedelta(minutes=i)), "type": "active_tick",
            "app": "com.apple.Terminal", "app_name": "Terminal"}))
    store.commit()

    out = daily_stats.compute_for_day(store, today_local())
    assert 9 <= out["active_minutes"] <= 11          # ~10 min, purely from ticks
    assert out["time_by_category"].get("building", 0) >= 9   # Terminal -> building
