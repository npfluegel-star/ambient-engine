from ambient.engine import embed
from ambient.llm import ollama_client


def test_embed_pending_noop_without_ollama(store, monkeypatch):
    monkeypatch.setattr(ollama_client, "OLLAMA_HOST", "http://127.0.0.1:1")
    ollama_client.reset_cache()
    assert embed.embed_pending(store) == 0
    assert embed.semantic_search(store, "acme") == []
    ollama_client.reset_cache()
