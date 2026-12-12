"""Big-tier generative calls (affinity CRM draft) are grounded in the user's voice and
routed to the big model — and degrade safely when retrieval/Ollama are empty."""

from ambient.engine import affinity_draft
from ambient.llm import ollama_client


def test_affinity_draft_grounds_in_voice_fast_preview(store, monkeypatch):
    store.execute("INSERT INTO voice (ref, source, text) VALUES (?,?,?)",
                  ("msg:v1", "message", "Loved the traction on Acme — let's move fast"))
    store.commit()
    seen = {}
    monkeypatch.setattr(ollama_client, "available", lambda *a, **k: True)

    def fake_reason(prompt, tier="small", **k):
        seen["prompt"] = prompt
        seen["tier"] = tier
        return "- point one\nNext steps: follow up"

    monkeypatch.setattr(ollama_client, "reason", fake_reason)
    out = affinity_draft.draft_note(store, "Acme", "Acme x Fund", ["Acme deck"])
    assert seen["tier"] == "small"                     # cheap fast preview (Claude does final)
    assert "Acme" in seen["prompt"]
    assert "move fast" in seen["prompt"]               # voice sample spliced in
    assert "Next steps" in out


def test_affinity_draft_safe_without_models(store, monkeypatch):
    # No voice rows, Ollama down → templated fallback, never raises.
    monkeypatch.setattr(ollama_client, "available", lambda *a, **k: False)
    out = affinity_draft.draft_note(store, "Beta", None, [])
    assert "Beta" in out and "Next steps" in out
