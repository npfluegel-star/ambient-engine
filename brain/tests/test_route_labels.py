"""Surface only the routing labels worth a human — and prove the detector isn't just silent.

Every label in this repo is Claude-authored, and they have been wrong two ways that cost real work: the
same act labeled `heavy` in six places and `plain` in four across three files, and labels bent to make a
score look right. This module exists to catch the first before it burns a set.

It currently reports 0 inconsistencies across 246 real cases. That is the correct answer — the
git-transport contradiction was fixed — but a detector that finds nothing is indistinguishable from a
broken one, so these tests plant the historical contradictions and require it to find them.
"""

import json

import pytest

from ambient.engine import route_labels as rl


def _write(tmp_path, name, cases):
    p = tmp_path / name
    p.write_text(json.dumps({"_README": ["fixture"],
                             "cases": [{"prompt": t, "route": r} for t, r in cases]}, indent=2))
    return p


# --------------------------------------------------------------- the contradiction that burned two sets

def test_finds_the_real_git_transport_contradiction(tmp_path):
    """THE case. These two were labeled differently in files written weeks apart, and a whole tuning
    round chased a target that could not be satisfied."""
    a = _write(tmp_path, "a.json", [
        ("Make sure everything is pushed and committed and then updated for my review", "plain")])
    b = _write(tmp_path, "b.json", [
        ("Ok make sure everything is committed and pushed and then updated for my review", "heavy")])
    found = rl.inconsistent_pairs(rl.load_sets([a, b]))
    assert len(found) == 1
    assert {found[0]["a"]["route"], found[0]["b"]["route"]} == {"plain", "heavy"}


def test_filler_does_not_hide_a_contradiction(tmp_path):
    """"Ok so push it" and "push it" are the same labelling question. Comparing raw text would let a
    contradiction hide behind a throat-clear."""
    p = _write(tmp_path, "a.json", [("push it to the monorepo now", "plain"),
                                    ("Ok so, yeah, push it to the monorepo now", "heavy")])
    assert len(rl.inconsistent_pairs(rl.load_sets([p]))) == 1


def test_same_prompt_same_label_is_not_flagged(tmp_path):
    p = _write(tmp_path, "a.json", [("push it to the monorepo now", "plain"),
                                    ("Ok push it to the monorepo now", "plain")])
    assert rl.inconsistent_pairs(rl.load_sets([p])) == []


def test_unrelated_prompts_with_different_labels_are_not_flagged(tmp_path):
    p = _write(tmp_path, "a.json", [("push it to the monorepo now", "plain"),
                                    ("overhaul the entire routing layer and rebuild the eval", "heavy")])
    assert rl.inconsistent_pairs(rl.load_sets([p])) == []


def test_the_live_label_sets_are_currently_consistent():
    """A regression guard on the FIXED state. If this starts failing, a new contradiction was
    introduced — which is exactly when someone needs to know, before it burns a measurement."""
    import pathlib
    paths = sorted(pathlib.Path(__file__).parent.glob("route_labels*.json"))
    if not paths:
        pytest.skip("no label sets present")
    found = rl.inconsistent_pairs(rl.load_sets(paths))
    assert not found, ("new label contradiction(s): " +
                       "; ".join(f'{c["a"]["route"]}/{c["b"]["route"]} {c["a"]["prompt"][:50]!r}'
                                 for c in found[:3]))


# --------------------------------------------------------------- the other two signals

def test_a_lone_label_among_disagreeing_neighbours_is_flagged(tmp_path):
    p = _write(tmp_path, "a.json", [
        ("commit the changes and push them up to main", "plain"),
        ("commit the changes and push them up to origin", "plain"),
        ("commit the changes and push them all up to main", "heavy"),
    ])
    lone = rl.lone_labels(rl.load_sets([p]))
    assert [x["case"]["route"] for x in lone] == ["heavy"]


def test_disputed_reports_classifier_disagreement(tmp_path):
    p = _write(tmp_path, "a.json", [("build the thing", "heavy"), ("hello there", "none")])
    d = rl.disputed(rl.load_sets([p]), classify=lambda t: "plain")
    assert len(d) == 2 and all(x["classifier"] == "plain" for x in d)


def test_a_classifier_that_raises_does_not_break_review(tmp_path):
    p = _write(tmp_path, "a.json", [("build the thing", "heavy")])
    def boom(_):
        raise RuntimeError("classifier exploded")
    assert rl.disputed(rl.load_sets([p]), classify=boom) == []


def test_review_survives_a_malformed_file(tmp_path):
    bad = tmp_path / "bad.json"; bad.write_text("{ not json")
    good = _write(tmp_path, "good.json", [("build the thing", "heavy")])
    r = rl.review([bad, good])
    assert r["total_cases"] == 1


# --------------------------------------------------------------- apply() is deliberately narrow

def test_apply_changes_exactly_one_label_and_records_why(tmp_path):
    p = _write(tmp_path, "a.json", [("one", "plain"), ("two", "plain")])
    assert rl.apply(p, 1, "heavy", note="two named parts") is True
    d = json.loads(p.read_text())
    assert [c["route"] for c in d["cases"]] == ["plain", "heavy"]
    assert any("by human review" in line and "two named parts" in line for line in d["_README"])


def test_apply_refuses_a_bad_route_index_or_no_op(tmp_path):
    """A tool that can bulk-rewrite labels can quietly move the benchmark. Every refusal here is a
    guard against that, not defensive noise."""
    p = _write(tmp_path, "a.json", [("one", "plain")])
    assert rl.apply(p, 0, "cub") is False          # a retired route
    assert rl.apply(p, 9, "heavy") is False        # out of range
    assert rl.apply(p, 0, "plain") is False        # already that value
    assert json.loads(p.read_text())["cases"][0]["route"] == "plain"
