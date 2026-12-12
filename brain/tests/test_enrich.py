from ambient.enrich import google_cal, ms_graph, poller
from ambient.enrich.timeutil import to_utc_z
from ambient.store import entities, enrichments


def test_to_utc_z_variants():
    assert to_utc_z("2026-06-24T17:00:00Z") == "2026-06-24T17:00:00Z"
    assert to_utc_z("2026-06-24T10:00:00-07:00") == "2026-06-24T17:00:00Z"
    assert to_utc_z("2026-06-24T17:00:00") == "2026-06-24T17:00:00Z"   # naive=UTC
    assert to_utc_z("2026-06-24T17:00:00.0000000") == "2026-06-24T17:00:00Z"  # 7-digit
    assert to_utc_z("2026-06-24") == "2026-06-24T00:00:00Z"            # all-day
    assert to_utc_z(None) is None
    assert to_utc_z("garbage") is None


def test_ms_map_event():
    raw = {
        "id": "AAMk123", "subject": "Acme Series A — diligence",
        "start": {"dateTime": "2026-06-24T17:00:00.0000000", "timeZone": "UTC"},
        "end": {"dateTime": "2026-06-24T17:30:00.0000000", "timeZone": "UTC"},
        "attendees": [{"emailAddress": {"address": "jane@acme.com"}},
                      {"emailAddress": {"address": "you@fund.com"}}],
        "organizer": {"emailAddress": {"address": "jane@acme.com"}},
        "location": {"displayName": "Zoom"}, "bodyPreview": "cap table",
    }
    rec = ms_graph.map_event(raw)
    assert rec["id"] == "ms:AAMk123"
    assert rec["source"] == "ms"
    assert rec["start"] == "2026-06-24T17:00:00Z"
    assert rec["end"] == "2026-06-24T17:30:00Z"
    assert rec["attendees"] == ["jane@acme.com", "you@fund.com"]
    assert rec["organizer"] == "jane@acme.com"
    assert rec["location"] == "Zoom"


def test_google_map_event_timed_and_allday():
    timed = google_cal.map_event({
        "id": "g1", "summary": "Beta sync",
        "start": {"dateTime": "2026-06-24T10:00:00-07:00"},
        "end": {"dateTime": "2026-06-24T10:30:00-07:00"},
        "attendees": [{"email": "x@beta.com"}],
        "organizer": {"email": "me@gmail.com"}, "description": "notes",
    })
    assert timed["id"] == "google:g1"
    assert timed["start"] == "2026-06-24T17:00:00Z"
    assert timed["attendees"] == ["x@beta.com"]
    assert timed["body_preview"] == "notes"

    allday = google_cal.map_event({
        "id": "g2", "summary": "Holiday",
        "start": {"date": "2026-07-04"}, "end": {"date": "2026-07-05"},
    })
    assert allday["start"] == "2026-07-04T00:00:00Z"


def test_poll_all_noop_when_unconfigured(store):
    # No ms_app.json / google_client.json present -> both report not configured.
    assert poller.status() == {"ms": False, "google": False}
    assert poller.poll_all(store) == {"ms": None, "google": None}


def test_mapped_event_tags_entity(store):
    eid = entities.get_or_create(store, "Acme Corp", "company")
    entities.add_alias(store, eid, "Acme")
    rec = ms_graph.map_event({
        "id": "m9", "subject": "Acme weekly",
        "start": {"dateTime": "2026-06-24T17:00:00"},
        "end": {"dateTime": "2026-06-24T17:30:00"},
    })
    rec["entity_id"] = entities.find_by_text(store, rec["title"])
    enrichments.upsert(store, rec)
    row = store.execute("SELECT entity_id FROM enrichments WHERE id='ms:m9'").fetchone()
    assert row["entity_id"] == eid
