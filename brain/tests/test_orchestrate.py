"""Orchestration-planner grounding — bundle shape, fail-open, certified-taste preference. No ollama."""

from ambient.engine import orchestrate
from ambient.store import judgments


def test_grounding_shape_on_empty_db(store):
    # fail-open: every section present and safe even with no judgments/sessions/prompts
    b = orchestrate.grounding(store, "ship the auth refactor across 6 files")
    for key in ("task", "relevant_judgments", "certified_taste", "topology_priors",
                "prompt_lifts", "frontier_moves", "plan_vocabulary", "caveats"):
        assert key in b
    assert b["task"].startswith("ship the auth")
    assert set(b["plan_vocabulary"]) == {
        "fan_out_width", "depth", "parallel_ratio", "verify_gate_count",
        "speculative_branches", "task_count"}
    assert b["topology_priors"]["underpowered"] is True          # no sessions → underpowered
    assert "suggestions" in b["caveats"].lower()


def test_certified_taste_surfaces_only_certified(store):
    # a certified judgment appears in certified_taste; a mere draft does not
    d1 = judgments.draft(store, {"kind": "structure", "situation": "wide file change",
                                 "rejected": "one serial pass", "chosen": "fan out per file",
                                 "why": "independent slices parallelize cleanly"})
    judgments.draft(store, {"kind": "taste", "situation": "x", "chosen": "keep it terse"})
    judgments.certify(store, d1, "certify")
    store.commit()
    b = orchestrate.grounding(store, "change many files at once")
    steers = [c["steer"] for c in b["certified_taste"]]
    assert any("fan out per file" in s for s in steers)          # the certified one is present
    assert all("keep it terse" not in s for s in steers)         # the un-certified draft is not


def test_render_returns_text(store):
    b = orchestrate.grounding(store, "do the thing")
    txt = orchestrate.render(b)
    assert isinstance(txt, str) and "Express the plan in:" in txt and "fan_out_width" in txt
