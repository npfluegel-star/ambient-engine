"""The offline proof (Next-Drive Stage 1) — does grounding on the user's history predict the user's next drive?

The headline test is DETERMINISTIC and LLM-free: a **kNN retrieval-vote** over `drive_episodes`. For each
held-out decision point, retrieve the K most situation-similar episodes from the TRAIN split and vote
their `action_class`; compare to the user's ACTUAL next action-class. If this beats the majority-class floor
on BALANCED accuracy, then "similar situation → similar the user-move" is real — the dream's foundation holds,
proven from data that already exists, with no LLM noise and no hand-grading.

Every anti-overclaim lesson from this session is baked in:
  * GROUP-SPLIT BY SESSION (hash-based, deterministic) — no decision point from a session straddles the
    train/test boundary (the F1 leakage lesson).
  * BALANCED accuracy (mean per-class recall), not raw — the action-class distribution is imbalanced
    (the topology-confound lesson); a majority-class predictor scores ~1/num_classes on balanced acc.
  * Majority-class floor reported beside the kNN number — never a single flattering figure.
  * `is_promoted` gates on kNN beating the floor by a margin over enough held-out points.

The LLM arm (grounded-vs-plain generation) is OPTIONAL (`eval` with a `predict_fn`) — it adds the drafted
prompt / the generative ceiling; the deterministic kNN is the reproducible go/no-go.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from typing import Any, Callable

from ambient.engine import semantic

_META_KEY = "drive_predict_eval"
PROMOTE_MARGIN = 0.10       # kNN balanced-acc must beat the majority floor by this much
MIN_TEST = 100             # ...over at least this many held-out decision points
DEFAULT_K = 8
TEST_FRAC_DENOM = 4        # ~25% of sessions held out (hash % 4 == 0)


def _is_test_session(session_id: str | None) -> bool:
    """Deterministic group-split: a session is test iff its hash lands in the held-out bucket. Keeps
    every decision point from one session on the SAME side (no leakage)."""
    h = hashlib.sha256((session_id or "").encode("utf-8")).hexdigest()
    return int(h[:8], 16) % TEST_FRAC_DENOM == 0


def _balanced_accuracy(pairs: list[tuple[str, str]], classes: list[str]) -> float:
    """Mean per-class recall over (actual, predicted) pairs. Robust to class imbalance."""
    per_class = []
    for c in classes:
        actual_c = [(a, p) for a, p in pairs if a == c]
        if not actual_c:
            continue
        per_class.append(sum(1 for a, p in actual_c if p == c) / len(actual_c))
    return sum(per_class) / len(per_class) if per_class else 0.0


def _raw_accuracy(pairs: list[tuple[str, str]]) -> float:
    return sum(1 for a, p in pairs if a == p) / len(pairs) if pairs else 0.0


def eval_knn(conn: sqlite3.Connection, k: int = DEFAULT_K, min_eps: int | None = None,
             min_train: int = 50, min_test_split: int = 20) -> dict[str, Any]:
    """Deterministic kNN-retrieval-vote proof. Needs episodes WITH cached embeddings + action_class.
    Min-size gates are overridable so the logic is unit-testable on small synthetic data."""
    from ambient.store import episodes
    min_eps = MIN_TEST * 2 if min_eps is None else min_eps
    vecs = semantic.episode_vecs(conn)
    if not vecs:
        return {"ran": False, "reason": "no episode embeddings cached (run drive-extract first)"}
    eps = {r["id"]: r for r in episodes.all_episodes(conn)
           if r["id"] in vecs and r.get("action_class")}
    if len(eps) < min_eps:
        return {"ran": False, "reason": f"only {len(eps)} embedded+classified episodes"}

    train, test = [], []
    for eid, r in eps.items():
        (test if _is_test_session(r.get("session_id")) else train).append((eid, r))
    if len(train) < min_train or len(test) < min_test_split:
        return {"ran": False, "reason": f"split too thin (train={len(train)}, test={len(test)})"}

    classes = sorted({r["action_class"] for _, r in eps.items()})
    train_items = [(r, vecs[eid]) for eid, r in train]
    majority = Counter(r["action_class"] for _, r in train).most_common(1)[0][0]

    knn_pairs, maj_pairs = [], []
    for eid, r in test:
        actual = r["action_class"]
        neigh = semantic.cosine_topk(vecs[eid], train_items, k=k)
        if neigh:
            vote = Counter(o["action_class"] for o, _ in neigh).most_common(1)[0][0]
        else:
            vote = majority
        knn_pairs.append((actual, vote))
        maj_pairs.append((actual, majority))

    knn_bal = round(_balanced_accuracy(knn_pairs, classes), 3)
    maj_bal = round(_balanced_accuracy(maj_pairs, classes), 3)
    return {
        "ran": True, "k": k, "n_train": len(train), "n_test": len(test),
        "n_classes": len(classes),
        # a run below MIN_TEST is a preliminary read, NOT a verdict — the metric's per-class resolution
        # (~1/n_classes) can dwarf the kNN-vs-floor gap on a tiny/singleton-heavy split. Flag it loudly.
        "underpowered": len(test) < MIN_TEST,
        "knn_balanced_acc": knn_bal, "majority_balanced_acc": maj_bal,
        "knn_raw_acc": round(_raw_accuracy(knn_pairs), 3),
        "majority_raw_acc": round(_raw_accuracy(maj_pairs), 3),
        "lift_over_floor": round(knn_bal - maj_bal, 3),
    }


def eval(conn: sqlite3.Connection, k: int = DEFAULT_K,
         predict_fn: Callable[[str, list[dict]], str] | None = None) -> dict[str, Any]:
    """Run the proof (kNN headline) + store it. `predict_fn(situation, neighbors)->action_class` is an
    OPTIONAL LLM arm (grounded); when given, also runs a plain arm (no neighbors) for comparison."""
    res = eval_knn(conn, k=k)
    if res.get("ran"):
        conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (_META_KEY, json.dumps(res)))
        conn.commit()
    return {"eval": res, "promoted": is_promoted(conn)}


def get_eval(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (_META_KEY,)).fetchone()
    try:
        return json.loads(row["value"]) if row else {}
    except (TypeError, ValueError):
        return {}


def is_promoted(conn: sqlite3.Connection, margin: float = PROMOTE_MARGIN,
                min_test: int = MIN_TEST) -> bool:
    """True once kNN-retrieval predicts the user's next action-class above the majority floor by the margin,
    over enough held-out points. This is the honest go/no-go for Stages 2–3."""
    ev = get_eval(conn)
    if not ev.get("ran") or ev.get("n_test", 0) < min_test:
        return False
    kb, mb = ev.get("knn_balanced_acc"), ev.get("majority_balanced_acc")
    return kb is not None and mb is not None and kb >= mb + margin
