from datetime import timedelta

from ambient.mcp import server
from ambient.store import queries as q
from ambient.store.queries import iso_z, utc_now


def _sess(store, start_iso, app="Claude", action="reviewing a PR", dwell=300):
    store.execute(
        "INSERT INTO sessions (start_ts, end_ts, app_name, action, dwell_seconds, "
        "labeled) VALUES (?,?,?,?,?,1)",
        (start_iso, start_iso, app, action, dwell))


def test_sessions_in_window_chronological_and_min_dwell(store):
    now = utc_now()
    _sess(store, iso_z(now - timedelta(hours=10)), app="A", dwell=300)  # 5 min, morning
    _sess(store, iso_z(now - timedelta(hours=1)), app="B", dwell=30)    # 30s, recent
    store.commit()
    rows = q.sessions_in_window(store, iso_z(now - timedelta(hours=24)), min_dwell=60)
    # B (30s) filtered out by min_dwell; only A survives.
    assert [r["app_name"] for r in rows] == ["A"]


def test_activity_timeline_covers_the_whole_day(store):
    now = utc_now()
    # A session 8 hours ago — the kind that recall_recent_activity (last 50) misses.
    _sess(store, iso_z(now - timedelta(hours=8)), app="Claude",
          action="reviewing a pull request", dwell=600)
    store.commit()
    out = server.activity_timeline(hours=24, min_minutes=1)
    assert out["session_count"] >= 1
    assert any(t["action"] == "reviewing a pull request" and t["app"] == "Claude"
               for t in out["timeline"])
    assert "by_app" in out and "meetings" in out and out["truncated"] is False


def test_recall_default_limit_raised(store):
    # The regression: the default limit must be generous, not 50.
    import inspect

    sig = inspect.signature(server.recall_recent_activity)
    assert sig.parameters["limit"].default >= 200


def test_recall_timeline_covers_full_window(store):
    # The exact bug: a morning session must surface via recall's timeline for a
    # wide window, not be truncated away by the raw-segment cap.
    now = utc_now()
    _sess(store, iso_z(now - timedelta(hours=9)), app="Claude",
          action="reviewing a pull request", dwell=600)
    store.commit()
    out = server.recall_recent_activity(window_minutes=24 * 60)
    assert "timeline" in out and "recent_segments" in out
    assert any(t["action"] == "reviewing a pull request" for t in out["timeline"])
