from ambient.config import paths
from ambient.engine import wipe
from ambient.ingest.normalize import normalize
from ambient.store import events
from ambient.store.queries import iso_z, utc_now


def test_wipe_clears_all_capture(store):
    p = paths()
    events.insert_event(store, normalize({
        "id": "0190a1b2-c3d4-7e5f-8a9b-000000000401",
        "ts": iso_z(utc_now()), "type": "keystroke",
        "app": "com.x", "app_name": "X", "window_title": "t", "text": "secret notes",
    }))
    store.execute("INSERT INTO mcp_audit(tool) VALUES ('search_history')")
    (p.spool_dir / "events-20260624.ndjson").write_text("encrypted-line\n")

    res = wipe.wipe_data(store, p)

    assert "events" in res["tables_cleared"]
    assert res["spool_files_wiped"] == 1
    assert events.count(store) == 0
    assert store.execute("SELECT COUNT(*) FROM mcp_audit").fetchone()[0] == 0
    assert store.execute("SELECT COUNT(*) FROM events_fts").fetchone()[0] == 0
    assert list(p.spool_dir.glob("*.ndjson")) == []
