"""Encryption layer — primarily that the store degrades cleanly without SQLCipher."""

from ambient.store import crypto, db, events
from ambient.ingest.normalize import normalize
from ambient.store.queries import iso_z, utc_now


def test_available_is_bool():
    assert isinstance(crypto.available(), bool)


def test_store_works_and_reports_unencrypted_when_sqlcipher_absent(store):
    # Without a working SQLCipher, connect() uses plain SQLite and the store works.
    events.insert_event(store, normalize({
        "id": "0190a1b2-c3d4-7e5f-8a9b-000000000801",
        "ts": iso_z(utc_now()), "type": "focus_switch",
        "app": "com.x", "app_name": "X", "window_title": "hi",
    }))
    assert events.count(store) == 1
    if not crypto.available():
        assert db.encryption_enabled() is False
