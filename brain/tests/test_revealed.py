"""Revealed-preference labeler — behavior → weighted endorse/reject rows. Deterministic, no ollama."""

from ambient.drive import revealed
from ambient.store import judgments


def _prompt(store, text, edits, errors, corrected):
    store.execute(
        "INSERT INTO code_prompts (session_id, project, ts, text, edits_after, commands_after, "
        "errors_after, corrected) VALUES ('s','p','t',?,?,0,?,?)",
        (text, edits, errors, corrected))


def test_prompt_signals(store):
    _prompt(store, "Refactor the parser to stream input cleanly", 2, 0, 0)   # effective → endorse
    _prompt(store, "no wait that broke it, revert and try the util", 1, 3, 1) # corrected → reject
    _prompt(store, "hmm what about the edge case here maybe", 0, 0, 0)        # ambiguous → abstain
    store.commit()
    rows = revealed._prompt_rows(store)
    by_src = {r["source"]: r for r in rows}
    assert set(by_src) == {"prompt_clean", "prompt_corrected"}               # ambiguous dropped
    assert by_src["prompt_clean"]["label"] == 1
    assert by_src["prompt_corrected"]["label"] == 0
    assert by_src["prompt_corrected"]["weight"] > by_src["prompt_clean"]["weight"]  # reject stronger


def test_judgment_signals(store):
    judgments.insert(store, {"kind": "rebuild", "provenance": "in_moment",
                             "context": "the current three-layer adapter is fighting us",
                             "steer": "scrap it, go back three steps and rebuild the flat pipeline"})
    judgments.insert(store, {"kind": "taste", "provenance": "in_moment",
                             "steer": "prefer the terse imperative phrasing over the hedged question"})
    rows = revealed._judgment_rows(store)
    srcs = {r["source"]: r for r in rows}
    # rebuild yields BOTH an endorsed steer and a rejected context; taste yields only the steer
    assert srcs["judgment_steer:rebuild"]["label"] == 1
    assert srcs["judgment_context:rebuild"]["label"] == 0
    assert srcs["judgment_steer:taste"]["label"] == 1
    assert "judgment_context:taste" not in srcs                              # taste = no reject
    # rebuild steer (0.6) outweighs taste steer (0.5) at equal in_moment confidence
    assert srcs["judgment_steer:rebuild"]["weight"] > srcs["judgment_steer:taste"]["weight"]


def test_confidence_scales_weight(store):
    judgments.insert(store, {"kind": "correction", "provenance": "mined", "confidence": 0.45,
                             "steer": "use the existing helper, do not write a new one"})
    row = next(r for r in revealed._judgment_rows(store) if r["source"] == "judgment_steer:correction")
    assert row["weight"] < revealed.STEER_ENDORSE_W["correction"]            # mined conf < 1.0 shrinks it


def test_summary_shape(store):
    _prompt(store, "Add a retry with backoff to the fetch call", 2, 0, 0)
    store.commit()
    s = revealed.summary(store)
    assert s["total"] >= 1 and s["endorse"] >= 1
    assert all(v > 0 for v in s["by_source"].values())
