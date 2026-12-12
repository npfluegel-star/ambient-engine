"""Relationship radar — people correctness. Every exclusion guard, on synthetic data."""

import json

import pytest
from datetime import timedelta

from ambient.engine import people
from ambient.ingest.normalize import normalize
from ambient.store import events
from ambient.store.queries import iso_z, utc_now

NOW = utc_now()


@pytest.fixture(autouse=True)
def _identity(monkeypatch):
    """Identity is env-configured (empty by default in the public release); pin a synthetic one."""
    monkeypatch.setattr(people, "OWNER_EMAILS", ["me@work.example"])
    monkeypatch.setattr(people, "INTERNAL_DOMAINS", ["work.example"])


def _present_event(store, i, ts):
    events.insert_event(store, normalize({
        "id": f"0190a1b2-c3d4-7e5f-8a9b-{i:012d}",
        "ts": ts, "type": "focus_switch", "app": "com.x", "app_name": "X",
        "window_title": "w"}))


def _meeting(store, uid, start_dt, attendees, title="Mtg", present=True):
    start, end = iso_z(start_dt), iso_z(start_dt + timedelta(minutes=30))
    store.execute(
        'INSERT INTO enrichments (id, source, kind, title, start, "end", attendees) '
        "VALUES (?,?,?,?,?,?,?)",
        (f"eventkit:{uid}", "eventkit", "calendar_event", title, start, end,
         json.dumps(attendees)))
    if present:                                  # activity at meeting time → "was there"
        _present_event(store, uid, start)


def test_external_person_met_thrice_appears(store):
    for i in range(3):
        _meeting(store, i, NOW - timedelta(days=40 - i * 10),
                 ["me@work.example", "founder@startup.example"])
    st = people.person_states(store)
    assert "founder@startup.example" in st
    assert st["founder@startup.example"]["meetings"] == 3
    assert st["founder@startup.example"]["name"] == "Founder"


def test_self_is_never_surfaced(store):
    # me@work.example is in OWNER_EMAILS AND the dominant attendee → excluded both ways
    for i in range(3):
        _meeting(store, i, NOW - timedelta(days=10 + i), ["me@work.example", "x@startup.example"])
    st = people.person_states(store)
    assert "me@work.example" not in st


def test_internal_teammates_excluded(store):
    _meeting(store, 1, NOW - timedelta(days=5), ["me@work.example", "colleague@work.example"])
    assert "colleague@work.example" not in people.person_states(store)


def test_bots_and_rooms_excluded(store):
    _meeting(store, 1, NOW - timedelta(days=5),
             ["me@work.example", "calendar-invite@lu.ma", "operations@work.example",
              "no-reply@startup.example", "founder@startup.example"])
    st = people.person_states(store)
    assert "founder@startup.example" in st                      # the real human survives
    for junk in ("calendar-invite@lu.ma", "operations@work.example", "no-reply@startup.example"):
        assert junk not in st


def test_big_meetings_excluded(store):
    big = ["me@work.example"] + [f"p{i}@startup.example" for i in range(8)]   # 9 attendees
    _meeting(store, 1, NOW - timedelta(days=5), big)
    assert people.person_states(store) == {}              # nobody from an all-hands


def test_invited_but_not_present_excluded(store):
    _meeting(store, 1, NOW - timedelta(days=5), ["me@work.example", "ghost@startup.example"],
             present=False)                               # no activity near it = a no-show
    assert "ghost@startup.example" not in people.person_states(store)


def test_name_only_attendees_skipped(store):
    _meeting(store, 1, NOW - timedelta(days=5), ["me@work.example", "Some Person"])
    assert people.person_states(store) == {}              # no '@' → too fuzzy to attribute


def test_emails_are_not_merged(store):
    # same human, two addresses → two separate entries (we never guess they're one person)
    _meeting(store, 1, NOW - timedelta(days=5),
             ["me@work.example", "jo@startup.example", "jo@gmail.com"])
    st = people.person_states(store)
    assert "jo@startup.example" in st and "jo@gmail.com" in st


# ── the trigger (propose-only, OFF by default) ────────────────────────────────────
def _enable(monkeypatch, on=True):
    from ambient import config
    s = config.Settings()
    s.relationship_radar = on
    monkeypatch.setattr(config.Settings, "load", classmethod(lambda cls, p=None: s))


def test_person_radar_is_off_by_default(store, monkeypatch):
    from ambient.engine import triggers
    _enable(monkeypatch, on=False)                  # default state
    _meeting(store, 1, NOW - timedelta(days=3), ["me@work.example", "founder@startup.example"])
    # People follow-ups ride inside scan_follow_up but are gated by relationship_radar.
    assert triggers.scan_follow_up(store, NOW) == []      # inert until enabled


def test_person_follow_up_fires_when_enabled(store, monkeypatch):
    from ambient.engine import triggers
    _enable(monkeypatch, on=True)
    _meeting(store, 1, NOW - timedelta(days=3), ["me@work.example", "founder@startup.example"])
    cids = triggers.scan_follow_up(store, NOW)
    assert len(cids) == 1
    row = store.execute("SELECT trigger, payload, suggested_prompt FROM catches "
                        "WHERE catch_id=?", (cids[0],)).fetchone()
    assert row["trigger"] == "follow_up"
    assert "founder@startup.example" in row["payload"]
    assert "do NOT send" in row["suggested_prompt"]          # propose-only instruction


def test_person_drift_fires_for_regular_then_quiet_contact(store, monkeypatch):
    from ambient.engine import triggers
    _enable(monkeypatch, on=True)
    for i in range(4):                              # met ~every 10d, last 30d ago → overdue
        _meeting(store, i, NOW - timedelta(days=70 - i * 10),
                 ["me@work.example", "vip@startup.example"])
    cids = triggers.scan_relationship_drift(store, NOW)
    trigs = {store.execute("SELECT trigger FROM catches WHERE catch_id=?", (c,)).fetchone()[0]
             for c in cids}
    assert "relationship_drift" in trigs


def test_self_never_produces_a_catch(store, monkeypatch):
    from ambient.engine import triggers
    _enable(monkeypatch, on=True)
    # only the user + a teammate present → nobody external → no catches at all
    _meeting(store, 1, NOW - timedelta(days=3), ["me@work.example", "colleague@work.example"])
    assert triggers.scan_follow_up(store, NOW) == []
    assert triggers.scan_relationship_drift(store, NOW) == []
