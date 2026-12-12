"""Pillar 4 — sharpen reps: the Standard manufactures deliberate-practice reps from the user's decision history,
scores prediction-vs-outcome (his rising-floor signal), and captures mismatches as new taste data."""

import json

from ambient.engine import sharpen as sharpen_engine
from ambient.store import episodes, judgments, sharpen


def _actual(store, rep_id):
    return store.execute("SELECT actual FROM sharpen_reps WHERE id=?", (rep_id,)).fetchone()[0]


def _certified_judgment(store, context, chosen, rejected):
    jid = judgments.draft(store, {"kind": "taste", "situation": context, "chosen": chosen,
                                  "rejected": rejected, "why": "because"})
    store.execute("UPDATE judgments SET status='certified' WHERE id=?", (jid,))
    store.commit()
    return jid


def test_judgment_compare_rep_withholds_then_reveals(store):
    jid = _certified_judgment(store, "how to verify autonomous coding",
                              chosen="independent re-derivation", rejected="two same-model passes agreeing")
    rep = sharpen_engine.next_rep(store)
    assert rep and rep["source_kind"] == "judgment_compare" and rep["source_ref"] == f"j:{jid}"
    p = json.loads(rep["presented"])
    assert "option_a" in p and "option_b" in p and "actual" not in p        # answer WITHHELD (not in payload)
    correct_label = _actual(store, rep["id"])                               # the truth lives only in the store
    res = sharpen.record_answer(store, rep["id"], correct_label, why="re-derivation is machine-anchored")
    assert res["correct"] is True and res["actual"] == correct_label


def test_rep_dedups_and_does_not_pile_up(store):
    _certified_judgment(store, "ctx", "chosen approach here", "rejected approach here")
    r1 = sharpen_engine.next_rep(store)
    r2 = sharpen_engine.next_rep(store)
    assert r1["id"] == r2["id"]                       # un-answered rep is returned, not a new one
    sharpen.record_answer(store, r1["id"], "A")
    assert sharpen_engine.next_rep(store) is None     # only one judgment, already repped → nothing new


def test_episode_predict_fallback_when_no_judgments(store):
    episodes.record(store, {"session_id": "s", "ts": "2026-07-14T00:00:00Z", "situation": "the deck",
                            "prior_action": "cloned the a partner deck template wholesale as the design",
                            "user_action": "scrap it", "action_class": "rebuild", "principle": "cloning is slop",
                            "source": "claude"})
    store.commit()
    rep = sharpen_engine.next_rep(store)
    assert rep["source_kind"] == "episode_predict"
    res = sharpen.record_answer(store, rep["id"], "rebuild", why="a clone is a dead approach")
    assert res["correct"] is True and res["actual"] == "rebuild"


def test_episode_rep_skips_error_noise(store):
    # an error/log line is not a real decision → skipped; a substantive action is used
    episodes.record(store, {"session_id": "s", "ts": "2026-07-14T00:00:00Z", "situation": "x",
                            "prior_action": "API Error: Unable to connect to API (FailedToOpenSocket)",
                            "user_action": "?", "action_class": "correct", "principle": "p", "source": "claude"})
    episodes.record(store, {"session_id": "s", "ts": "2026-07-14T00:00:01Z", "situation": "the deck design",
                            "prior_action": "shipped a flat AI-default layout as the final deck",
                            "user_action": "redline it", "action_class": "redline", "principle": "slop",
                            "source": "claude"})
    store.commit()
    rep = sharpen_engine.next_rep(store)
    assert rep["source_ref"] == "e:2026-07-14T00:00:01Z"    # the error episode was skipped


def test_mismatch_is_captured_as_taste_signal(store):
    _certified_judgment(store, "ctx", "chosen X", "rejected Y")
    rep = sharpen_engine.next_rep(store)
    wrong = "B" if _actual(store, rep["id"]) == "A" else "A"
    sharpen.record_answer(store, rep["id"], wrong, why="I'd actually prefer the other now")
    ms = sharpen.mismatches(store)
    assert len(ms) == 1 and ms[0]["predicted_why"] == "I'd actually prefer the other now"


def test_calibration_tracks_accuracy(store):
    for i in range(3):
        _certified_judgment(store, f"ctx{i}", f"chosen {i}", f"rejected {i}")
    for _ in range(3):
        rep = sharpen_engine.next_rep(store)
        sharpen.record_answer(store, rep["id"], _actual(store, rep["id"]))       # predict the truth → always correct
    cal = sharpen.calibration(store)
    assert cal["answered"] == 3 and cal["consistency"] == 1.0


def test_accept_is_a_winnable_prediction(store):
    # a non-intervention turn → actual "accept", so predicting "accept" is correct (not a dead option)
    episodes.record(store, {"session_id": "s", "ts": "2026-07-14T00:00:00Z", "situation": "the build",
                            "prior_action": "implemented add(a,b) and ran the tests — all green, shipping it",
                            "user_action": "great, ship", "action_class": "commit", "principle": "",
                            "source": "claude"})
    store.commit()
    rep = sharpen_engine.next_rep(store)
    assert rep["source_kind"] == "episode_predict" and _actual(store, rep["id"]) == "accept"
    assert sharpen.record_answer(store, rep["id"], "accept")["correct"] is True


def test_empty_safe(store):
    assert sharpen_engine.next_rep(store) is None
    assert sharpen.calibration(store)["consistency"] is None
