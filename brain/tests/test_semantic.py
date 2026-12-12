"""Semantic layer: cosine math + graceful fallback when ollama is unavailable.

Tests run with ollama DISABLED (conftest `_no_ollama`), so this verifies the non-breaking contract:
semantic returns empty → callers fall back to keyword/token. cosine_topk is pure numpy (no I/O).
"""

from ambient.engine import semantic


def test_cosine_topk_ranks_by_similarity():
    q = [1.0, 0.0, 0.0]
    items = [("same", [1.0, 0.0, 0.0]), ("orth", [0.0, 1.0, 0.0]), ("near", [0.9, 0.1, 0.0])]
    ranked = semantic.cosine_topk(q, items, k=3)
    assert [obj for obj, _ in ranked] == ["same", "near", "orth"]
    assert ranked[0][1] > ranked[1][1] > ranked[2][1]


def test_cosine_topk_handles_empty_and_zero():
    assert semantic.cosine_topk([], [("a", [1.0])]) == []
    assert semantic.cosine_topk([0.0, 0.0], [("a", [1.0, 1.0])]) == []  # zero query vec
    assert semantic.cosine_topk([1.0, 0.0], []) == []


def test_semantic_gated_on_ollama(store):
    # ollama disabled in tests → the semantic surface degrades to empty (callers fall back)
    assert semantic.available() is False
    assert semantic.embed("anything") is None
    assert semantic.similar_judgments(store, "anything") == []
    assert semantic.theme_clusters(store) == []
    assert semantic.embed_judgments_pending(store) == 0


def test_relevant_falls_back_to_keyword_when_semantic_off(store):
    from ambient.store import judgments
    from ambient.engine import drive_like_me
    judgments.insert(store, {"kind": "correction", "provenance": "in_moment",
                             "steer": "no, use the existing parser util, don't write a new one"})
    res = drive_like_me.relevant(store, "I wrote a new parser helper")  # ollama off → keyword path
    assert res["matches"] and "parser" in res["matches"][0]["steer"]
