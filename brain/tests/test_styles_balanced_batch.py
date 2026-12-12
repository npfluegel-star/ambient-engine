"""Phase 2 Component B — styles.balanced_batch: same-source top-K + bottom-K so grading yields within-source variance."""

from ambient.store import styles


def _cand(sig, source, consistency):
    return {"signature": sig, "kind": "style", "source": source, "principle": sig,
            "frequency": 5, "applicable_n": 10, "effectiveness": None, "consistency": consistency,
            "evidence": {"note": sig}, "provenance": []}


def test_balanced_batch_returns_strongest_and_weakest_of_one_source(store):
    # 6 detector candidates spanning strong→weak, plus a what_works one that must NOT leak in
    for i, c in enumerate([0.95, 0.9, 0.8, 0.5, 0.4, 0.35]):
        styles.insert(store, _cand(f"style:d{i}", "detector", c))
    styles.insert(store, _cand("style:ww0", "what_works", 0.99))
    store.commit()

    batch = styles.balanced_batch(store, "detector", n=4)
    sigs = [b["signature"] for b in batch]
    assert len(batch) == 4
    assert all(b["source"] == "detector" for b in batch)        # never leaks another source
    assert "style:d0" in sigs and "style:d1" in sigs            # strongest (likely accepts)
    assert "style:d5" in sigs and "style:d4" in sigs            # weakest (likely rejects) → within-source variance
    # a middle one is dropped (that's the point — surface the gradient extremes)
    assert "style:d2" not in sigs or "style:d3" not in sigs


def test_balanced_batch_returns_all_when_small(store):
    styles.insert(store, _cand("style:a", "detector", 0.9))
    styles.insert(store, _cand("style:b", "detector", 0.4))
    store.commit()
    batch = styles.balanced_batch(store, "detector", n=12)
    assert {b["signature"] for b in batch} == {"style:a", "style:b"}   # ≤ n → return all


def test_balanced_batch_n1_is_not_degenerate(store):
    """n=1 must return exactly one row (the strongest), not the whole pool via rows[-0:]."""
    for i, c in enumerate([0.9, 0.6, 0.4]):
        styles.insert(store, _cand(f"style:x{i}", "detector", c))
    store.commit()
    batch = styles.balanced_batch(store, "detector", n=1)
    assert len(batch) == 1 and batch[0]["signature"] == "style:x0"


def test_balanced_batch_excludes_already_graded(store):
    sid_strong = styles.insert(store, _cand("style:s", "detector", 0.9))
    styles.insert(store, _cand("style:w", "detector", 0.4))
    store.commit()
    styles.grade(store, sid_strong, "accept")                  # graded → leaves the 'proposed' pool
    batch = styles.balanced_batch(store, "detector", n=12)
    assert {b["signature"] for b in batch} == {"style:w"}       # only the ungraded remains
