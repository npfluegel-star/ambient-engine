from fastapi.testclient import TestClient

from ambient.store import catches, entities
from ambient.surface.api import app


def _make_catch(conn):
    eid = entities.get_or_create(conn, "Acme Corp", "company")
    bundle = {
        "catch_id": "c-123", "trigger": "meeting_reentry",
        "headline": "Back from the Acme Corp meeting", "entity": "Acme Corp",
        "rationale": "meeting ended; you returned",
        "window": {"from": "2026-06-24T11:30:00Z", "to": "2026-06-24T11:31:00Z"},
        "related_meetings": [], "recent_activity": [], "semantic_hits": [],
        "suggested_prompt": "Draft follow-up for Acme Corp.",
        "summary": "Acme context.", "status": "new", "schema_v": 1,
    }
    return catches.insert(conn, bundle, eid, dedup_key="meeting_reentry:c-123")


def test_surface_flow(store):
    cid = _make_catch(store)
    client = TestClient(app)

    h = client.get("/health").json()
    assert h["ok"] is True and h["catches_new"] == 1

    listing = client.get("/catches").json()["catches"]
    assert listing[0]["catch_id"] == cid
    assert listing[0]["entity"] == "Acme Corp"  # name, not id
    assert listing[0]["suggested_prompt"].startswith("Draft follow-up")

    full = client.get(f"/catch/{cid}").json()
    assert full["entity"] == "Acme Corp"

    acted = client.post("/act", json={"catch_id": cid, "action": "acted"})
    assert acted.json()["status"] == "acted"
    # No longer in the 'new' list.
    assert client.get("/catches").json()["catches"] == []


def test_act_validation(store):
    client = TestClient(app)
    assert client.post("/act", json={"catch_id": "x", "action": "nope"}).status_code == 400
    assert client.post("/act", json={"catch_id": "missing", "action": "acted"}).status_code == 404
