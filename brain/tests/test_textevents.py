import sqlite3

from ambient.engine import resolve as R
from ambient.ingest.normalize import normalize
from ambient.store import db, entities, events
from ambient.store.queries import iso_z, utc_now


def _text_ev(i, typ, text, title=None):
    return normalize({
        "id": f"0190a1b2-c3d4-7e5f-8a9b-0000000001{i:02d}",
        "ts": iso_z(utc_now()), "type": typ,
        "app": "com.tinyspeck.slackmacgap", "app_name": "Slack",
        "window_title": title, "text": text, "is_idle": False,
    })


def test_keystroke_and_ocr_roundtrip(store):
    assert events.insert_event(store, _text_ev(1, "keystroke", "ping Acme founder re term sheet"))
    assert events.insert_event(store, _text_ev(2, "screen_ocr", "Acme Corp Q3 revenue $4.2M"))
    assert events.count(store) == 2
    row = store.execute("SELECT text FROM events WHERE type='screen_ocr'").fetchone()
    assert "revenue" in row["text"]


def test_text_is_searchable(store):
    events.insert_event(store, _text_ev(3, "keystroke", "draft email to Beta Inc about pricing"))
    hits = store.execute(
        "SELECT rowid FROM events_fts WHERE events_fts MATCH ?", ("pricing",)
    ).fetchall()
    assert len(hits) == 1


def test_entity_resolves_from_text_without_title(store):
    eid = entities.get_or_create(store, "Acme Corp", "company")
    entities.add_alias(store, eid, "Acme")
    events.insert_event(store, _text_ev(4, "screen_ocr", "notes from the Acme diligence call"))
    assert R.resolve_pending(store, use_llm=False) == 1
    row = store.execute("SELECT entity_id FROM events WHERE type='screen_ocr'").fetchone()
    assert row["entity_id"] == eid


def test_migration_adds_text_column(tmp_path):
    # Simulate a pre-v2 events table lacking the `text` column.
    p = tmp_path / "old.sqlite"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE events (rowid_alias INTEGER PRIMARY KEY, id TEXT, "
              "ts TEXT, type TEXT, window_title TEXT)")
    c.commit()
    c.row_factory = sqlite3.Row
    db._migrate(c)
    cols = {r["name"] for r in c.execute("PRAGMA table_info(events)").fetchall()}
    assert "text" in cols
    c.close()
