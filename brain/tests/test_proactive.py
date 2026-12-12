from datetime import datetime, timedelta

from ambient.engine import triggers
from ambient.engine.daily_stats import _LOCAL
from ambient.ingest.normalize import normalize
from ambient.store import events
from ambient.store.queries import iso_z, utc_now


def test_meeting_prep_fires_then_dedups(store):
    now = utc_now()
    store.execute(
        'INSERT INTO enrichments (id, source, kind, title, start, "end", attendees) '
        "VALUES (?,?,?,?,?,?,?)",
        ("eventkit:m1", "eventkit", "calendar_event", "the user <> Alex",
         iso_z(now + timedelta(minutes=8)), iso_z(now + timedelta(minutes=38)),
         '["alex@x.com"]'))
    store.commit()

    cids = triggers.scan_meeting_prep(store, now)
    assert len(cids) == 1
    assert triggers.scan_meeting_prep(store, now) == []   # dedup_key=meeting_prep:m1
    row = store.execute("SELECT trigger, headline FROM catches").fetchone()
    assert row["trigger"] == "meeting_prep"
    assert "the user <> Alex" in row["headline"]


def test_meeting_prep_skips_far_off_meeting(store):
    now = utc_now()
    store.execute(
        'INSERT INTO enrichments (id, source, kind, title, start, "end") '
        "VALUES (?,?,?,?,?,?)",
        ("eventkit:m2", "eventkit", "calendar_event", "Later",
         iso_z(now + timedelta(hours=3)), iso_z(now + timedelta(hours=4))))
    store.commit()
    assert triggers.scan_meeting_prep(store, now) == []   # outside PREP_LEAD_MIN


def test_daily_review_fires_after_hour(store):
    now_local = datetime.now(_LOCAL).replace(hour=20, minute=0, second=0, microsecond=0)
    events.insert_event(store, normalize({
        "id": "0190a1b2-c3d4-7e5f-8a9b-000000000aa1",
        "ts": iso_z(now_local.replace(hour=9).astimezone()), "type": "focus_switch",
        "app": "com.x", "app_name": "X", "window_title": "morning work"}))
    store.commit()

    cids = triggers.scan_daily_review(store, now_local)
    assert len(cids) == 1
    assert triggers.scan_daily_review(store, now_local) == []  # once/day dedup
    assert store.execute(
        "SELECT trigger FROM catches").fetchone()["trigger"] == "daily_review"
