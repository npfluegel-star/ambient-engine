"""Hybrid retrieval: RRF fusion, bm25 fallback when the vector side is down, and voice
embedding backfill (folded from edge-llm-kit's overfetch→compress)."""

from ambient.engine import embed, retrieval


def test_rrf_rewards_agreement():
    # 'b' ranks high in both lists → should win the fusion.
    fused = retrieval._rrf([["a", "b", "c"], ["b", "x", "y"]])
    assert fused[0] == "b"


def test_rrf_single_ranking_preserves_order():
    assert retrieval._rrf([["a", "b", "c"]]) == ["a", "b", "c"]


def _seed_voice(store, rows):
    for ref, source, text in rows:
        store.execute("INSERT INTO voice (ref, source, text) VALUES (?,?,?)",
                      (ref, source, text))
    store.commit()


def test_retrieve_falls_back_to_bm25_when_vectors_absent(store, monkeypatch):
    # voice_knn returns [] (Ollama/vec down) → pure bm25, no crash, real results.
    monkeypatch.setattr(embed, "voice_knn", lambda *a, **k: [])
    _seed_voice(store, [("m:1", "message", "let's sync on the oauth migration Monday")])
    out = retrieval.retrieve(store, "oauth migration", limit=5)
    assert any("oauth" in r["text"].lower() for r in out)


def test_retrieve_fuses_bm25_and_vector(store, monkeypatch):
    _seed_voice(store, [
        ("m:1", "message", "the oauth token refresh flow"),
        ("g:1", "git", "fix pkce verifier in the oauth handler")])
    # Vector side surfaces the git row; fusion should include it even if bm25 ranked it lower.
    monkeypatch.setattr(embed, "voice_knn", lambda *a, **k: [
        {"source": "git", "text": "fix pkce verifier in the oauth handler"}])
    out = retrieval.retrieve(store, "oauth pkce", limit=5)
    texts = [r["text"] for r in out]
    assert any("pkce" in t for t in texts)
    assert len(out) <= 5


def test_embed_voice_pending_populates_vec_voice(store, monkeypatch):
    monkeypatch.setattr(embed.ollama_client, "available", lambda *a, **k: True)
    monkeypatch.setattr(embed.ollama_client, "embed", lambda text, **k: [0.1] * 768)
    _seed_voice(store, [("m:1", "message", "hello world reference point")])
    n = embed.embed_voice_pending(store, limit=10)
    assert n == 1
    assert store.execute("SELECT embedded FROM voice WHERE ref='m:1'").fetchone()[0] == 1
    # second pass: nothing new (already embedded)
    assert embed.embed_voice_pending(store, limit=10) == 0


def test_embed_voice_reembed_is_idempotent(store, monkeypatch):
    # Regression: a voice id already present in vec_voice must re-embed cleanly (vec0
    # rejects INSERT OR REPLACE) instead of crashing the brain loop.
    monkeypatch.setattr(embed.ollama_client, "available", lambda *a, **k: True)
    monkeypatch.setattr(embed.ollama_client, "embed", lambda text, **k: [0.2] * 768)
    _seed_voice(store, [("m:1", "message", "a reference point")])
    assert embed.embed_voice_pending(store, limit=10) == 1
    # Force the crash scenario: row back to un-embedded while its vector still exists.
    store.execute("UPDATE voice SET embedded = 0 WHERE ref = 'm:1'")
    store.commit()
    assert embed.embed_voice_pending(store, limit=10) == 1   # no UNIQUE-constraint crash
