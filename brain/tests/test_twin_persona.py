from ambient.engine import twin
from ambient.store import catches


def test_list_open_projects_and_ranks(store):
    for cid, rel in (("low", 0.1), ("high", 0.9)):
        store.execute(
            "INSERT INTO catches (catch_id,trigger,status,dedup_key,payload,"
            "suggested_prompt,headline,relevance) VALUES (?,?,?,?,?,?,?,?)",
            (cid, "briefing", "new", f"d{cid}", "{}", f"do {cid}", f"H {cid}", rel))
    store.commit()
    rows = catches.list_open(store, "new")
    assert [r["catch_id"] for r in rows] == ["high", "low"]   # ranked by relevance
    assert rows[0]["suggested_prompt"] == "do high"           # compact projection
    assert "payload" not in rows[0]


def test_list_open_empty_is_safe(store):
    assert catches.list_open(store, "new") == []


def test_compose_persona_shape(store):
    p = twin.compose_persona(store, "draft a follow-up email")
    assert {"task", "voice_refs", "prompting_tips", "exemplar_prompts",
            "best_prompts", "current_focus"} <= set(p)
    assert p["task"] == "draft a follow-up email"
    assert isinstance(p["voice_refs"], list)
    assert isinstance(p["prompting_tips"], list)


def test_compose_persona_empty_db_is_safe(store):
    # Fresh db: no voice/prompts/events → everything empty, never raises.
    p = twin.compose_persona(store, "anything")
    assert p["voice_refs"] == []
    assert p["best_prompts"] == []
    assert p["current_focus"] is None


def test_compose_persona_surfaces_voice(store):
    store.execute(
        "INSERT INTO voice (ref, source, text) VALUES (?,?,?)",
        ("msg:t1", "message", "Sounds great, let's sync on the deal Monday"))
    store.commit()
    p = twin.compose_persona(store, "deal", query="deal Monday sync")
    texts = [r["text"] for r in p["voice_refs"]]
    assert any("deal" in t.lower() for t in texts)
