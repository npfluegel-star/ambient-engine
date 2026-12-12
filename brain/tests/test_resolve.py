import json

from ambient.engine import resolve as R
from ambient.ingest.normalize import normalize
from ambient.llm import ollama_client
from ambient.store import entities, events
from ambient.store.queries import iso_z, utc_now


def _ev(i, title):
    return normalize({
        "id": f"0190a1b2-c3d4-7e5f-8a9b-0000000000{i:02d}",
        "ts": iso_z(utc_now()), "type": "focus_switch",
        "app": "com.x", "app_name": "App", "window_title": title,
        "dwell_seconds": 3, "is_idle": False,
    })


# ---- entity store ----

def test_get_or_create_idempotent(store):
    a = entities.get_or_create(store, "Acme Corp", "company")
    b = entities.get_or_create(store, "Acme Corp")
    assert a == b


def test_find_by_text_word_boundary(store):
    eid = entities.get_or_create(store, "Acme Corp")
    entities.add_alias(store, eid, "Acme")
    assert entities.find_by_text(store, "Acme Corp — Series A deck") == eid
    assert entities.find_by_text(store, "meeting about Acme") == eid
    # 'Acme' inside another word must not match.
    assert entities.find_by_text(store, "Acmeology paper") is None


def test_longest_alias_wins(store):
    big = entities.get_or_create(store, "Acme Corp")
    small = entities.get_or_create(store, "Acme Health")
    entities.add_alias(store, big, "Acme Corp")
    entities.add_alias(store, small, "Acme")
    # Text contains both 'Acme' and 'Acme Corp'; the longer alias should win.
    assert entities.find_by_text(store, "the Acme Corp deck") == big


# ---- resolution pass ----

def test_resolve_pending_tags_events(store):
    eid = entities.get_or_create(store, "Acme Corp", "company")
    entities.add_alias(store, eid, "Acme")
    events.insert_event(store, _ev(1, "Acme Corp — Series A deck"))
    events.insert_event(store, _ev(2, "Acme Series A — diligence call"))
    events.insert_event(store, _ev(3, "lunch menu"))

    n = R.resolve_pending(store, use_llm=False)
    assert n == 2

    rows = store.execute(
        "SELECT window_title, entity_id FROM events ORDER BY window_title"
    ).fetchall()
    by_title = {r["window_title"]: r["entity_id"] for r in rows}
    assert by_title["Acme Corp — Series A deck"] == eid
    assert by_title["Acme Series A — diligence call"] == eid
    assert by_title["lunch menu"] is None


def test_llm_attempt_marked_once(store, monkeypatch):
    # Ollama down -> propose returns None; event marked llm_tried so it isn't retried.
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:1")
    ollama_client.reset_cache()
    events.insert_event(store, _ev(9, "untyped musings with no entity"))
    R.resolve_pending(store, use_llm=True)
    row = store.execute(
        "SELECT entity_id, llm_tried FROM events WHERE window_title LIKE 'untyped%'"
    ).fetchone()
    assert row["entity_id"] is None
    assert row["llm_tried"] == 1
    ollama_client.reset_cache()


def test_seed_from_config(tmp_path, monkeypatch, store):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    (tmp_path / "entities.json").write_text(json.dumps([
        {"canonical": "Acme Corp", "kind": "company", "aliases": ["Acme", "ACME"]},
        {"canonical": "Jane Doe", "kind": "person"},
    ]))
    seeded = R.seed_from_config(store)
    assert seeded == 2
    assert entities.find_by_text(store, "call with Acme") is not None


# ---- graceful degradation when Ollama is absent ----

def test_ollama_absent_is_graceful(monkeypatch):
    monkeypatch.setattr(ollama_client, "OLLAMA_HOST", "http://127.0.0.1:1")
    ollama_client.reset_cache()
    assert ollama_client.available() is False
    assert ollama_client.embed("hello") is None
    assert ollama_client.generate("hi") is None
    ollama_client.reset_cache()
