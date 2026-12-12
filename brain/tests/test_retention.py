from datetime import timedelta

from ambient.config import Settings
from ambient.engine import retention
from ambient.ingest.normalize import normalize
from ambient.store import events
from ambient.store.queries import iso_z, utc_now


def _ev(i, text, ts, app_name="Slack", title="chan"):
    return normalize({
        "id": f"0190a1b2-c3d4-7e5f-8a9b-0000000002{i:02d}",
        "ts": ts, "type": "keystroke", "app": "com.x",
        "app_name": app_name, "window_title": title, "text": text,
    })


def test_purge_nulls_then_deletes(store):
    now = utc_now()
    events.insert_event(store, _ev(1, "fresh secret plans", iso_z(now)))
    events.insert_event(store, _ev(2, "stale memo text", iso_z(now - timedelta(days=10))))
    events.insert_event(store, _ev(3, "ancient", iso_z(now - timedelta(days=200))))

    res = retention.purge(store, Settings(text_retention_days=2, event_retention_days=90))
    assert res["text_nulled"] == 1   # the 10-day-old one
    assert res["events_deleted"] == 1  # the 200-day-old one

    rows = {r["id"][-2:]: r for r in store.execute(
        "SELECT id, text FROM events").fetchall()}
    assert rows["01"]["text"] == "fresh secret plans"  # recent kept
    assert rows["02"]["text"] is None                  # nulled
    assert "03" not in rows                            # deleted


def test_purged_text_leaves_fts(store):
    now = utc_now()
    events.insert_event(store, _ev(4, "confidential acquisition", iso_z(now - timedelta(days=10))))
    # Before purge: searchable by the text.
    assert store.execute(
        "SELECT 1 FROM events_fts WHERE events_fts MATCH 'confidential'").fetchone()

    retention.purge(store, Settings(text_retention_days=2, event_retention_days=90))

    # Text dropped from the index; app/title still indexed.
    assert store.execute(
        "SELECT 1 FROM events_fts WHERE events_fts MATCH 'confidential'").fetchone() is None
    assert store.execute(
        "SELECT 1 FROM events_fts WHERE events_fts MATCH 'Slack'").fetchone()
