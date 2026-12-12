"""The dashboard feed must contain ZERO raw capture — only safe aggregates."""

import json
from datetime import timedelta

from ambient.ingest.normalize import normalize
from ambient.store import catches, entities, enrichments, events
from ambient.store.queries import iso_z, utc_now
from ambient.sync.feed import build_feed

SECRET_TEXT = "SUPERSECRET-keystroke-content-4111111111111111"
SECRET_TITLE = "PrivateDocTitle-do-not-leak"


def test_feed_is_whitelist_only(store):
    now = utc_now()
    # Capture an event whose raw text/title are sensitive.
    eid = entities.get_or_create(store, "Acme Corp", "company")
    ev = normalize({
        "id": "0190a1b2-c3d4-7e5f-8a9b-000000000501",
        "ts": iso_z(now), "type": "keystroke", "app": "com.x", "app_name": "Notes",
        "window_title": SECRET_TITLE, "text": SECRET_TEXT, "dwell_seconds": 42,
    })
    events.insert_event(store, ev)
    # A second Notes event a minute earlier so per-app time (now ENGAGED time, which
    # needs a gap between events) has an interval to attribute to Notes.
    events.insert_event(store, normalize({
        "id": "0190a1b2-c3d4-7e5f-8a9b-000000000502",
        "ts": iso_z(now - timedelta(minutes=1)), "type": "focus_switch",
        "app": "com.x", "app_name": "Notes", "window_title": "safe"}))
    store.execute("UPDATE events SET entity_id = ?", (eid,))
    enrichments.upsert(store, {
        "id": "ms:1", "source": "ms", "kind": "calendar_event",
        "title": "Acme sync", "start": iso_z(now), "end": iso_z(now),
        "attendees": ["jane@acme.com"],
    })
    catches.insert(store, {
        "catch_id": "c1", "trigger": "entity_reentry", "headline": "Back on Acme Corp",
        "window": {"from": iso_z(now), "to": iso_z(now)},
        "recent_activity": [{"window_title": SECRET_TITLE, "text": SECRET_TEXT}],
        "summary": "x",
    }, eid, "entity_reentry:c1")

    feed = build_feed(store)
    blob = json.dumps(feed)

    # The sensitive raw capture must NOT appear anywhere in the feed.
    assert SECRET_TEXT not in blob
    assert SECRET_TITLE not in blob

    # The safe aggregates ARE present.
    assert feed["time_by_app"][0]["app"] == "Notes"
    assert feed["catches"][0]["headline"] == "Back on Acme Corp"
    assert feed["catches"][0]["entity"] == "Acme Corp"
    assert feed["meetings"][0]["title"] == "Acme sync"
    assert feed["entities"][0]["name"] == "Acme Corp"
    # Catches expose only summary fields — never recent_activity.
    assert "recent_activity" not in feed["catches"][0]


def test_build_stats_aggregates_no_prompt_leak(store):
    store.execute("INSERT INTO code_sessions (session_id, project, started_at, "
                  "ended_at, prompts, commands, edits) VALUES ('s1','ambient',?,?,4,10,7)",
                  (iso_z(utc_now()), iso_z(utc_now())))
    store.execute("INSERT INTO code_prompts (session_id, project, text, edits_after, "
                  "errors_after, corrected) VALUES ('s1','ambient',"
                  "'SECRET-PROMPT-do-not-leak `mod.py`',3,0,0)")
    store.commit()
    feed = build_feed(store)
    bs = feed["build_stats"]
    assert bs["totals"]["edits"] == 7 and bs["projects"][0]["project"] == "ambient"
    assert "SECRET-PROMPT-do-not-leak" not in json.dumps(feed)   # prompt text stays home
