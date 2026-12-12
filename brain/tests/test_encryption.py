"""SQLCipher round-trip — skipped when the driver isn't built in this env."""

import sqlite3

import pytest

from ambient.config import paths
from ambient.ingest.normalize import normalize
from ambient.mcp import server
from ambient.store import crypto, db, events
from ambient.store.queries import iso_z, utc_now

pytestmark = pytest.mark.skipif(not crypto.available(),
                                reason="sqlcipher3 not built in this environment")


def test_encrypt_search_decrypt_roundtrip(store):
    # The key is data-dir-scoped (db.key in the temp AMBIENT_DATA_DIR), so this
    # is naturally isolated from any real key.
    p = paths()
    events.insert_event(store, normalize({
        "id": "0190a1b2-c3d4-7e5f-8a9b-0000000000ab",
        "ts": iso_z(utc_now()), "type": "screen_ocr",
        "app": "com.x", "app_name": "X", "window_title": "Acme deck",
        "text": "Acme revenue numbers",
    }))
    store.close()
    db_path = str(p.db_path)
    try:
        crypto.encrypt_db(db_path)
        conn = db.connect(p)
        assert crypto.active() is True
        assert db.encryption_enabled() is True
        assert len(server.search_history("acme")["hits"]) == 1  # FTS under cipher
        conn.close()
        with pytest.raises(sqlite3.DatabaseError):  # plain sqlite can't read it
            sqlite3.connect(db_path).execute("SELECT 1 FROM events").fetchone()
    finally:
        try:
            crypto.decrypt_db(db_path)
        finally:
            crypto.delete_key()  # never leave a stray key in the Keychain
