"""Tests for the v2 catch/trigger decision framework (see docs/CATCH-REDESIGN.md).

Focus: the redesign's load-bearing behaviors — entity-kind gating, frequency
caps, higher activation bars, consolidation, and the intentionally-quiet reactive
tick — not the old reactive re-entry triggers (deleted as the 90% noise source).
"""

import json
import uuid
from datetime import timedelta

from ambient.engine import triggers
from ambient.ingest.normalize import normalize
from ambient.store import catches, entities, enrichments, events
from ambient.store.queries import iso_z, utc_now


# --- fixtures ---------------------------------------------------------------
def _event(store, eid, title, ts, dwell=4):
    ev = normalize({
        "id": str(uuid.uuid4()), "ts": ts, "type": "focus_switch",
        "app": "com.apple.Keynote", "app_name": "Keynote",
        "window_title": title, "dwell_seconds": dwell,
    })
    events.insert_event(store, ev)
    store.execute("UPDATE events SET entity_id = ? WHERE id = ?", (eid, ev["id"]))


def _bulk(store, eid, name, count, day_offsets, dwell=4):
    """Insert `count` events for entity `eid`, cycling through the given day offsets
    so we can control both engagement volume and distinct-day count (kind gating)."""
    now = utc_now()
    for i in range(count):
        off = day_offsets[i % len(day_offsets)]
        _event(store, eid, f"{name} — note {i}",
               iso_z(now - timedelta(days=off, minutes=i)), dwell)


def _seed_entity(store, name="Acme Corp"):
    eid = entities.get_or_create(store, name)          # kind defaults to 'unknown'
    entities.add_alias(store, eid, name)
    return eid


# --- meeting prep -----------------------------------------------------------
def test_meeting_prep_fires_for_real_meeting(store):
    now = utc_now()
    eid = _seed_entity(store)
    enrichments.upsert(store, {
        "id": "ms:p1", "source": "ms", "kind": "calendar_event",
        "title": "Acme Corp — partner sync",
        "start": iso_z(now + timedelta(minutes=5)),
        "end": iso_z(now + timedelta(minutes=35)),
        "attendees": ["jane@acme.com"],
    })
    fired = triggers.scan_meeting_prep(store, now)
    assert len(fired) == 1
    payload = json.loads(catches.list_by_status(store, "new")[0]["payload"])
    assert payload["trigger"] == "meeting_prep"
    assert "Acme" in payload["headline"]
    # Idempotent.
    assert triggers.scan_meeting_prep(store, now) == []


def test_meeting_prep_skips_titleless_solo_hold(store):
    now = utc_now()
    enrichments.upsert(store, {
        "id": "ms:p2", "source": "ms", "kind": "calendar_event",
        "title": "",  # titleless focus block, no attendees, no entity -> nothing to prep
        "start": iso_z(now + timedelta(minutes=5)),
        "end": iso_z(now + timedelta(minutes=35)),
        "attendees": [],
    })
    assert triggers.scan_meeting_prep(store, now) == []


# --- entity-kind gating (the core fix) -------------------------------------
def test_relationship_drift_gated_to_work_entities(store):
    now = utc_now()
    # A real recurring workstream: 40 touches across 4 distinct days ~17d ago
    # -> infer_kind == 'project' (a work entity) -> eligible.
    work = _seed_entity(store, "Acme Corp")
    _bulk(store, work, "Acme Corp", 40, [17, 18, 19, 20])
    # A one-off unknown: 40 touches but ALL on the same day, no calendar
    # corroboration -> infer_kind == 'unknown' -> gated OUT.
    junk = _seed_entity(store, "Widget Viewer")
    _bulk(store, junk, "Widget Viewer", 40, [17])

    assert entities.is_work_entity(store, work) is True
    assert entities.is_work_entity(store, junk) is False

    fired = triggers.scan_relationship_drift(store, now)
    assert len(fired) == 1
    payload = json.loads(catches.list_by_status(store, "new")[0]["payload"])
    assert payload["trigger"] == "relationship_drift"
    assert "Acme Corp" in payload["headline"]


def test_relationship_drift_honors_learned_sensitivity(store):
    now = utc_now()
    eid = _seed_entity(store, "Acme Corp")
    # 40 touches across 4 days ending ~12d ago -> days_since ~12, below the
    # default 14-day cold bar, so it does NOT fire by default.
    _bulk(store, eid, "Acme Corp", 40, [12, 13, 14, 15])
    assert triggers.scan_relationship_drift(store, now) == []

    # Raise sensitivity so the cold threshold (14 / sensitivity) drops below 12.
    store.execute("INSERT INTO meta(key,value) VALUES('tuning',?)",
                  (json.dumps({"relationship_drift": 2.0}),))
    assert len(triggers.scan_relationship_drift(store, now)) == 1


# --- follow-up radar --------------------------------------------------------
def test_follow_up_fires_after_meeting_without_follow_through(store):
    now = utc_now()
    eid = _seed_entity(store, "Acme Corp")
    # A meeting about Acme that ended 3 days ago (makes it a 'deal' + owed follow-up).
    enrichments.upsert(store, {
        "id": "ms:f1", "source": "ms", "kind": "calendar_event",
        "title": "Acme Corp — diligence",
        "start": iso_z(now - timedelta(days=3, minutes=30)),
        "end": iso_z(now - timedelta(days=3)),
        "attendees": ["jane@acme.com"],
    })
    # Last touch was right at the meeting end — nothing since.
    _event(store, eid, "Acme Corp — deck", iso_z(now - timedelta(days=3)))

    fired = triggers.scan_follow_up(store, now)
    assert len(fired) == 1
    payload = json.loads(catches.list_by_status(store, "new")[0]["payload"])
    assert payload["trigger"] == "follow_up"
    assert "Acme Corp" in payload["headline"]
    assert triggers.scan_follow_up(store, now) == []  # dedup


# --- frequency caps ---------------------------------------------------------
def test_frequency_cap_blocks_when_quota_exhausted(store):
    now = utc_now()
    # Pre-fill the rolling-24h window with the cap's worth of drift catches.
    cap = triggers.CAPS["relationship_drift"]
    for i in range(cap):
        store.execute(
            "INSERT INTO catches (catch_id, trigger, status, payload, dedup_key, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (f"pre{i}", "relationship_drift", "new", "{}", f"pre{i}", iso_z(now)))
    # A genuinely eligible work entity exists...
    eid = _seed_entity(store, "Acme Corp")
    _bulk(store, eid, "Acme Corp", 40, [17, 18, 19, 20])
    # ...but the quota is spent, so nothing new is emitted this window.
    assert triggers.scan_relationship_drift(store, now) == []


# --- reactive tick is intentionally quiet ----------------------------------
def test_reactive_scan_is_noop(store):
    now = utc_now()
    eid = _seed_entity(store, "Acme Corp")
    _event(store, eid, "Acme Corp — model", iso_z(now))
    # v1 would fire entity_reentry here; v2's per-tick scan is deliberately silent.
    assert triggers.scan(store, now) == []
    assert triggers.scan(store) == []


# --- daily briefing (consolidated, once/day) -------------------------------
def test_daily_briefing_fires_once_per_day(store):
    # A fixed UTC that is 11:00 Pacific — safely past BRIEFING_HOUR.
    from datetime import datetime, timezone
    now = datetime(2026, 7, 8, 18, 0, tzinfo=timezone.utc)
    eid = _seed_entity(store, "Acme Corp")
    _event(store, eid, "Acme Corp — morning", iso_z(now - timedelta(minutes=30)))

    fired = triggers.scan_daily_briefing(store, now)
    assert len(fired) == 1
    payload = json.loads(catches.list_by_status(store, "new")[0]["payload"])
    assert payload["trigger"] == "daily_briefing"
    # Once per local day.
    assert triggers.scan_daily_briefing(store, now) == []


def test_scan_periodic_runs_clean_on_empty_store(store):
    # No events/enrichments — must not raise, and emit nothing.
    assert triggers.scan_periodic(store) == []
