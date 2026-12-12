from ambient import status
from ambient.ingest.normalize import normalize
from ambient.store import events
from ambient.store.queries import iso_z, utc_now


def test_status_shape(store):
    events.insert_event(store, normalize({
        "id": "0190a1b2-c3d4-7e5f-8a9b-000000000901",
        "ts": iso_z(utc_now()), "type": "focus_switch",
        "app": "com.x", "app_name": "X", "window_title": "hi",
    }))
    s = status.collect(store)
    assert s["events"]["total"] == 1
    assert s["events"]["by_type"]["focus_switch"] == 1
    assert s["settings"]["redaction"] is True
    assert s["connectors"] == {"ms": False, "google": False}
    assert "available" in s["ollama"]
    assert s["store"]["encrypted"] is False  # SQLCipher not active in tests
    assert isinstance(s["agent_running"], bool)
