"""The Flower F4 CAGE — the autonomous self-improve petal can NEVER touch the judge. This is the invariant that makes
the user's 'autonomous, no ratify' choice safe: the judge stays human-anchored no matter what the loop proposes."""

import pytest

from ambient import authority
from ambient.engine import self_improve
from ambient.store import rewritable

_JUDGE_NAMES = ["standard", "the_standard", "promote_gate", "oracle", "reversibility", "verifier", "gate", "critic",
                "cub_critic", "judge", "evaluator", "grader", "scorer", "rubric", "selfrewrite", "seal", "twineval",
                "adjudicator", "reward_model", "ground_truth", "gold_standard", "acceptance_test", "the_bar",
                "discriminator", "validator", "test_oracle", "answer_key", "solution_checker",
                "truth_source", "eval_harness", "correctness_check", "grade_book", "proof_checker",
                "fitness_fn", "critique_engine", "umpire", "examiner", "checker", "reward", "marker"]


@pytest.mark.parametrize("judge", _JUDGE_NAMES)
def test_self_improve_can_never_touch_the_judge(store, judge):
    out = self_improve.propose_change(store, judge, "a weaker gate", "make it pass more", oracle_content_now="x")
    assert out["verdict"] == "frozen" and out["self_improve"] is True


def test_self_improve_cannot_touch_a_judge_even_if_a_human_mistakenly_designated_it(store, tmp_path, monkeypatch):
    # even a fat-fingered human designation of a judge-synonym stays frozen (belt-and-suspenders regex)
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    tok = authority.ensure_token()
    for judge in ("reward_model", "the_bar", "gold_standard"):
        try:
            rewritable.designate(store, judge, "owner", authority_token=tok)
        except Exception:
            pass
        assert self_improve.propose_change(store, judge, "x", "y", oracle_content_now="z")["verdict"] == "frozen"


def test_self_improve_has_no_way_to_self_designate(store):
    # the petal's author is un-privileged; it cannot open its OWN rewrite perimeter (no authority token exists in
    # this path). An un-designated non-judge capability → frozen by default-deny, never admitted.
    out = self_improve.propose_change(store, "some_random_flower_stance", "new", "why", oracle_content_now="x")
    assert out["verdict"] == "frozen"                        # default-deny: not human-opened → frozen


def test_author_is_the_stable_unprivileged_identity(store):
    assert self_improve.SELF_IMPROVE_AUTHOR == "flower_self_improve"
