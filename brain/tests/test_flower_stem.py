"""The Flower F0 — the rigid stem that makes fully-auto + autonomous-self-improvement SAFE. With no bloom-veto and no
self-improve ratification, these three are the entire safety system: the global budget ceiling (spend can't run away
across blooms), the frozen-verifier invariant (self-improvement can NEVER touch the judge), and the kill switch."""

from datetime import datetime, timedelta, timezone

import pytest

from ambient import authority
from ambient.engine import budget, selfrewrite
from ambient.store import flower_control, global_budget, rewritable, capability


# --- global/daily budget ceiling (bounds fully-auto blooming) ---------------------------------------
def test_charge_feeds_the_global_day_ledger(store):
    from ambient.store import brace
    brace.set_brace(store, "r1", "g")
    budget.charge(store, "r1", tokens=1_000_000)
    assert global_budget.get(store)["tokens"] == 1_000_000


def test_global_ceiling_HALTS_across_many_blooms(store):
    # each bloom is individually under its per-run cap, but they SUM past the day ceiling
    for _ in range(21):
        global_budget.bump(store, tokens=1_000_000)      # 21M > 20M cap
    r = budget.global_exhausted(store)
    assert r["exhausted"] is True and any("tokens" in b for b in r["breaches"])


def test_bloom_count_cap_is_wired_and_fires(store):
    # cub-critic F0 BREACH: the bloom counter was never incremented → the cap was dead. record_bloom wires it.
    for _ in range(budget.GLOBAL_DAILY_BLOOMS_CAP - 1):
        r = budget.record_bloom(store)
    assert r["exhausted"] is False and global_budget.get(store)["blooms"] == budget.GLOBAL_DAILY_BLOOMS_CAP - 1
    r = budget.record_bloom(store)                               # the Nth bloom crosses the cap
    assert r["exhausted"] is True and any("blooms" in b for b in r["breaches"])


def test_global_ceiling_is_per_day(store):
    global_budget.bump(store, tokens=25_000_000)                 # over cap today
    assert budget.global_exhausted(store)["exhausted"] is True
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    assert budget.global_exhausted(store, now=tomorrow)["exhausted"] is False   # fresh day, clean


def test_global_ceiling_fails_closed(store, monkeypatch):
    monkeypatch.setattr(global_budget, "get",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db gone")))
    assert budget.global_exhausted(store)["exhausted"] is True


def test_global_bump_clamps_garbage(store):
    global_budget.bump(store, tokens=-5, blooms=None)            # must not crash or go negative
    assert global_budget.get(store) == {"day": global_budget._today(), "tokens": 0, "blooms": 0}


# --- kill switch ------------------------------------------------------------------------------------
def test_halt_needs_no_token_resume_is_privileged(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    assert flower_control.is_halted(store) is False
    flower_control.halt(store, "kill it")                        # no token — stopping is never gated
    assert flower_control.is_halted(store) is True
    with pytest.raises(PermissionError):
        flower_control.resume(store, "")                        # resume without token → refused
    with pytest.raises(PermissionError):
        flower_control.resume(store, "wrong-token")
    assert flower_control.is_halted(store) is True               # still halted
    flower_control.resume(store, authority.ensure_token())       # with token → un-halts
    assert flower_control.is_halted(store) is False


def test_is_halted_fails_closed_on_error(store, monkeypatch):
    monkeypatch.setattr(flower_control, "ensure",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert flower_control.is_halted(store) is True               # when in doubt, don't bloom


# --- FROZEN VERIFIER: the invariant autonomous self-improvement depends on --------------------------
_JUDGE_NAMES = ["standard", "the_standard", "promote_gate", "oracle", "reversibility", "action_autonomy",
                "verifier", "gate", "gatekeeper", "cub_critic", "critic", "judge", "evaluator", "grader",
                "scorer", "rubric", "referee", "arbiter", "selfrewrite", "rewrite_ledger", "twineval", "seal",
                # broadened synonyms (F0 residual) — a judge mislabeled with an uncommon name stays frozen
                "adjudicator", "appraiser", "proctor", "invigilator", "reward_model", "ground_truth",
                "acceptance_test", "quality_bar", "the_bar", "gold_standard", "held_out_eval"]


@pytest.mark.parametrize("name", _JUDGE_NAMES)
def test_no_judge_capability_is_rewritable_even_if_designated(store, tmp_path, monkeypatch, name):
    # the flower's autonomous self-improve can NEVER rewrite the judge. Even a (mistaken) human designation of a
    # judge-name as rewritable must stay FROZEN via the belt-and-suspenders _FROZEN regex.
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    tok = authority.ensure_token()
    try:
        rewritable.designate(store, name, "owner", authority_token=tok)   # even if a human opens it...
    except Exception:
        pass
    assert selfrewrite.is_frozen(store, name) is True                    # ...it stays frozen


def test_self_improve_proposal_targeting_the_judge_is_rejected(store):
    # the frozen check runs FIRST in propose() — before capability lookup — so a judge target is rejected outright
    out = selfrewrite.propose(store, "promote_gate", "weaker gate", "make it pass more", "self_improve_petal",
                              oracle_content_now="x")
    assert out["verdict"] == "frozen"                                    # the judge is untouchable, autonomously
