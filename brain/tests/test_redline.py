"""Redline-gate grounding — only intervention episodes, deduped principles, redline-first."""

from ambient.engine import redline
from ambient.store import episodes


def _ep(store, cls, principle, user_move="do X", sid="s1", ts="t"):
    episodes.record(store, {"session_id": sid, "ts": ts + cls + principle[:5],
                            "situation": "s", "prior_action": "p", "user_action": user_move,
                            "action_class": cls, "principle": principle, "source": "claude"})


def test_digest_only_interventions(store):
    _ep(store, "redline", "reject AI slop, design it properly")
    _ep(store, "rebuild", "scrap the local optimum and rebuild")
    _ep(store, "commit", "SHOULD NOT APPEAR — not an intervention")
    _ep(store, "next_subtask", "ALSO NOT AN INTERVENTION")
    store.commit()
    d = redline.digest(store)
    assert d["n_intervene"] == 2
    blob = " ".join(d["principles"])
    assert "AI slop" in blob and "local optimum" in blob
    assert "SHOULD NOT APPEAR" not in blob and "NOT AN INTERVENTION" not in blob


def test_digest_dedups_and_orders_redline_first(store):
    _ep(store, "correct", "a correction principle", ts="a")
    _ep(store, "redline", "the redline principle", ts="b")
    _ep(store, "redline", "the redline principle", user_move="again", ts="c")  # dup principle
    store.commit()
    d = redline.digest(store)
    # redline ordered before correct, and the duplicate principle appears once
    assert d["principles"][0].startswith("- [redline]")
    assert sum(1 for p in d["principles"] if "the redline principle" in p) == 1


def test_digest_text_empty_when_no_interventions(store):
    _ep(store, "commit", "just a commit")
    store.commit()
    assert redline.digest_text(store) == ""


def test_digest_text_shape(store):
    _ep(store, "redline", "reject half-measures")
    store.commit()
    txt = redline.digest_text(store)
    assert "redline patterns" in txt and "reject half-measures" in txt


def test_has_flag_detects_marker():
    assert episodes.has_flag("... ⚠ the user — you might redline this: it's a half-measure") is True
    assert episodes.has_flag("I redlined the parser earlier") is False   # no ⚠ marker
    assert episodes.has_flag("⚠ warning but nothing about the gate") is False
    assert episodes.has_flag(None) is False


def test_gate_eval_precision_recall(store):
    # 4 flagged turns: 3 led to a real intervention (tp), 1 didn't (fp).
    # 2 interventions were NOT flagged (fn). Rest proceed.
    def add(sid, cls, flagged):
        episodes.record(store, {"session_id": sid, "ts": sid, "situation": "s", "prior_action": "p",
                                "user_action": f"prompt {sid}", "action_class": cls,
                                "flagged": flagged, "source": "qwen"})
    add("a", "correct", 1); add("b", "redline", 1); add("c", "rebuild", 1)  # tp x3
    add("d", "continue", 1)                                                  # fp x1
    add("e", "correct", 0); add("f", "pivot", 0)                             # fn x2
    add("g", "next_subtask", 0); add("h", "commit", 0)                       # tn
    store.commit()
    ev = redline.gate_eval(store)
    assert ev["tp"] == 3 and ev["fp"] == 1 and ev["fn"] == 2
    assert ev["precision"] == 0.75            # 3/4 flags were real
    assert ev["recall"] == 0.6                # 3/5 interventions caught
