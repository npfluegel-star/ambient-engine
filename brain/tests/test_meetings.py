from datetime import timedelta

from ambient.engine import daily_stats, meetings
from ambient.engine.daily_stats import _bounds, _parse, today_local
from ambient.ingest.normalize import normalize
from ambient.store import events
from ambient.store.queries import iso_z, utc_now


def _ev(store, i, ts, app="com.x", app_name="X", title="w"):
    events.insert_event(store, normalize({
        "id": f"0190a1b2-c3d4-7e5f-8a9b-{i:012d}",
        "ts": ts, "type": "focus_switch", "app": app, "app_name": app_name,
        "window_title": title}))


def _cal(store, uid, start, end, title="Mtg"):
    store.execute(
        'INSERT INTO enrichments (id, source, kind, title, start, "end") '
        "VALUES (?,?,?,?,?,?)",
        (f"eventkit:{uid}", "eventkit", "calendar_event", title, start, end))


def test_is_generic_entity():
    from ambient.store.entities import is_generic
    assert is_generic("Claude") and is_generic("Google") and is_generic("LinkedIn")
    assert not is_generic("Report-2026") and not is_generic("Jordan Smith")


def test_meeting_windows_drops_blip(store):
    now = utc_now()
    _ev(store, 0, iso_z(now - timedelta(minutes=5)), app_name="Granola")  # lone blip
    store.commit()
    assert meetings.meeting_windows(store, *_bounds(today_local())) == []   # <60s dropped


def test_is_meeting_app():
    assert meetings.is_meeting_app("Granola")
    assert meetings.is_meeting_app("Microsoft Teams")
    assert meetings.is_meeting_app("Google Chrome", "Meet - Standup")
    assert not meetings.is_meeting_app("Google Chrome", "GitHub")
    assert not meetings.is_meeting_app("Terminal")


def test_meeting_windows_app_active(store):
    now = utc_now()
    base = now - timedelta(minutes=30)
    for i in range(5):
        _ev(store, i, iso_z(base + timedelta(minutes=i)), app_name="Granola")
    store.commit()
    w = meetings.meeting_windows(store, *_bounds(today_local()))
    assert len(w) == 1


def test_meeting_windows_attended_not_noshow(store):
    now = utc_now()
    _cal(store, "m1", iso_z(now - timedelta(minutes=40)), iso_z(now - timedelta(minutes=10)), "Attended")
    _ev(store, 100, iso_z(now - timedelta(minutes=25)))           # activity inside it
    _cal(store, "m2", iso_z(now - timedelta(minutes=200)), iso_z(now - timedelta(minutes=190)), "NoShow")
    store.commit()

    w = meetings.meeting_windows(store, *_bounds(today_local()))
    covered = lambda t: any(ws <= _parse(t) <= we for ws, we in w)  # noqa: E731
    assert covered(iso_z(now - timedelta(minutes=25)))             # attended
    assert not covered(iso_z(now - timedelta(minutes=195)))        # no-show excluded


def test_static_call_counts_as_active_meeting(store):
    now = utc_now()
    start, end = now - timedelta(minutes=40), now - timedelta(minutes=20)
    _cal(store, "m1", iso_z(start), iso_z(end), "Standup")
    _ev(store, 0, iso_z(start - timedelta(minutes=1)))   # just before (presence + brackets gap)
    _ev(store, 1, iso_z(end + timedelta(minutes=1)))     # just after  (brackets gap)
    store.commit()

    out = daily_stats.compute_for_day(store, today_local())
    assert out["meetings_attended"] == 1
    assert out["meeting_minutes"] >= 18                  # ~20min call counted as active
    assert out["time_by_category"].get("meetings", 0) >= 18


def test_app_active_minutes_is_bounded(store):
    now = utc_now()
    base = now - timedelta(minutes=70)
    for i in range(5):                                   # ~4 min engaged
        _ev(store, i, iso_z(base + timedelta(minutes=i)), app_name="Terminal")
    _ev(store, 9, iso_z(now - timedelta(minutes=1)), app_name="Terminal")  # 60min+ gap, excluded
    store.commit()

    res = daily_stats.app_active_minutes(store, iso_z(now - timedelta(hours=2)))
    term = next(a for a in res if a["app"] == "Terminal")
    assert term["active_minutes"] <= 6                   # NOT the 70-min span raw dwell would give
