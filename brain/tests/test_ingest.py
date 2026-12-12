import json

import pytest

from ambient.ingest.normalize import NormalizeError, normalize
from ambient.store import events

SAMPLE = {
    "id": "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b",
    "ts": "2026-06-24T10:42:01-07:00",
    "type": "focus_switch",
    "app": "com.microsoft.Outlook",
    "app_name": "Outlook",
    "window_title": "Acme Corp — Series A deck",
    "dwell_seconds": 0,
    "prev_app": "com.tinyspeck.slackmacgap",
    "is_idle": False,
    "source": "agent",
    "schema_v": 1,
}


def test_init_creates_tables(store):
    names = {
        r["name"]
        for r in store.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    assert {"events", "enrichments", "catches", "entities"} <= names


def test_event_roundtrip(store):
    ev = normalize(SAMPLE)
    assert events.insert_event(store, ev) is True

    row = events.get_by_id(store, SAMPLE["id"])
    assert row is not None
    assert row["app_name"] == "Outlook"
    assert row["window_title"] == "Acme Corp — Series A deck"
    assert row["is_idle"] == 0
    assert events.count(store) == 1


def test_insert_is_idempotent(store):
    ev = normalize(SAMPLE)
    assert events.insert_event(store, ev) is True
    assert events.insert_event(store, ev) is False  # duplicate id
    assert events.count(store) == 1


def test_fts_search_finds_event(store):
    events.insert_event(store, normalize(SAMPLE))
    hits = store.execute(
        "SELECT rowid FROM events_fts WHERE events_fts MATCH ?", ("acme",)
    ).fetchall()
    assert len(hits) == 1


def test_normalize_rejects_bad_records():
    with pytest.raises(NormalizeError):
        normalize({"ts": "x", "type": "focus_switch"})  # no id
    with pytest.raises(NormalizeError):
        normalize({"id": "x", "ts": "t", "type": "nonsense"})  # bad type


def test_ndjson_line_parses():
    line = json.dumps(SAMPLE)
    ev = normalize(json.loads(line))
    assert ev["type"] == "focus_switch"
