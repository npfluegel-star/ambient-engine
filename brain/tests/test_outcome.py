"""Dense outcome model — trains on code_prompts, calibrated, eval-gated, fail-open."""

from ambient.drive import outcome


def _add(store, text, effective):
    # effective (prompts._effective) = edits_after>=1 AND not corrected AND errors_after<=1
    store.execute(
        "INSERT INTO code_prompts (session_id, project, ts, text, edits_after, commands_after, "
        "errors_after, corrected) VALUES ('s','p','t',?,?,0,?,?)",
        (text, 2 if effective else 0, 0, 0 if effective else 1))


def _seed_separable(store, n_each=130):
    # imperative+target prompts land; vague questions don't → a learnable signal
    for i in range(n_each):
        _add(store, f"Refactor the parser in `mod{i}.py` to stream the input", True)
        _add(store, f"what do you think we should maybe do about thing {i}", False)
    store.commit()


def test_predict_fail_open_without_model(store):
    assert outcome.predict(store, "anything") is None
    assert outcome.is_promoted(store) is False


def test_train_and_promote_on_separable_data(store):
    _seed_separable(store)
    res = outcome.train(store)
    assert res["stored"] is True
    assert res["eval"]["auc"] >= outcome.PROMOTE_AUC   # beats chance
    assert outcome.is_promoted(store)
    hi = outcome.predict(store, "Refactor the auth module in `auth.py` to stream")
    lo = outcome.predict(store, "what do you think maybe we could try here")
    assert hi is not None and lo is not None and hi > lo


def test_random_labels_do_not_promote(store):
    # REGRESSION for the leakage bug: a model on NOISE (random labels, unique texts so grouping is
    # exercised) must have grouped-CV AUC ≈ chance → NOT promoted. Catches inflated-AUC overclaim.
    import random
    rng = random.Random(0)
    for i in range(320):
        _add(store, f"do the task number {i} for the project", rng.random() < 0.45)
    store.commit()
    res = outcome.train(store)
    assert "grouped" in res.get("eval", {}).get("cv", "")   # group-aware CV is used
    assert outcome.is_promoted(store) is False               # noise doesn't beat chance → dormant


def test_is_promoted_false_on_thin_data(store):
    for i in range(40):  # < MIN_ROWS
        _add(store, f"do thing {i}", i % 2 == 0)
    store.commit()
    res = outcome.train(store)
    assert res["stored"] is False
    assert outcome.is_promoted(store) is False


def test_featurize_shape():
    v = outcome.featurize("Refactor the parser to stream")
    assert len(v) == len(outcome.FEATURE_NAMES)
