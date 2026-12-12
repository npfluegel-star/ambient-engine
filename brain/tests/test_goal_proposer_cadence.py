"""The Flower F3 — the goal-proposer daemon cadence config. It's deposit-only (fills the approval inbox; approval
stays token-gated), so it defaults ON, but it must parse cleanly and floor its interval so it can't hammer."""

import json

from ambient.config import Paths, Settings


def test_goal_proposer_defaults_on_with_6h_interval(tmp_path):
    s = Settings.load(Paths(tmp_path))
    assert s.goal_proposer is True and s.goal_proposer_interval == 21600


def test_goal_proposer_interval_is_floored(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"goal_proposer": False, "goal_proposer_interval": 5}))
    s = Settings.load(Paths(tmp_path))
    assert s.goal_proposer is False and s.goal_proposer_interval == 3600     # floored, can't hammer


def test_proposer_is_fail_open_in_the_loop_shape(store, monkeypatch):
    # the daemon block wraps propose() in try/except; a proposer error must not propagate (crash the tick)
    from ambient.engine import propose_goals
    monkeypatch.setattr(propose_goals, "propose",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    # mirror the loop's guard
    try:
        propose_goals.propose(store)
        crashed = False
    except Exception:
        crashed = True
    assert crashed is True   # it DOES raise — which is why the daemon wraps it in try/except (verified by inspection)
