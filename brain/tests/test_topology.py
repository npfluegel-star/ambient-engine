"""Topology→outcome analysis — pure stats + honest reporting (no model, no learner)."""

from ambient.engine import topology


def _session(store, sid, agents, plan, clean_prompts, dirty_prompts):
    store.execute(
        "INSERT INTO code_sessions (session_id, project, agents, plan_gates, prompts) "
        "VALUES (?,?,?,?,?)", (sid, "p", agents, plan, clean_prompts + dirty_prompts))
    for i in range(clean_prompts):   # _effective = edits>=1, not corrected, errors<=1
        store.execute("INSERT INTO code_prompts (session_id, ts, text, edits_after, "
                      "commands_after, errors_after, corrected) VALUES (?,?,?,?,0,?,?)",
                      (sid, "t", f"clean {i}", 2, 0, 0))
    for i in range(dirty_prompts):
        store.execute("INSERT INTO code_prompts (session_id, ts, text, edits_after, "
                      "commands_after, errors_after, corrected) VALUES (?,?,?,?,0,?,?)",
                      (sid, "t", f"dirty {i}", 0, 3, 1))
    store.commit()


def test_pearson_and_partial():
    assert round(topology._pearson([1, 2, 3, 4], [2, 4, 6, 8]), 3) == 1.0
    assert round(topology._pearson([1, 2, 3, 4], [8, 6, 4, 2]), 3) == -1.0
    assert topology._pearson([1, 1, 1], [1, 2, 3]) is None       # zero variance → None
    # partialling out a confound that fully explains x and y kills the correlation: the residuals
    # are ~0, so partial correlation is None (no variance left) or ~0 — either is "no signal".
    z = [1.0, 2.0, 3.0, 4.0, 5.0]
    pr = topology._partial(z, z, z)
    assert pr is None or abs(pr) < 1e-6


def test_significance_gate():
    assert topology._significant(0.9, 40) is True
    assert topology._significant(0.1, 40) is False               # tiny r → not significant
    assert topology._significant(0.9, 3) is False                # too few samples


def test_report_detects_signal_and_flags_power(store):
    # 8 sessions: fan-out perfectly tracks clean-rate → positive, significant correlation
    for i in range(4):
        _session(store, f"hi{i}", agents=8, plan=1, clean_prompts=9, dirty_prompts=1)
        _session(store, f"lo{i}", agents=0, plan=0, clean_prompts=1, dirty_prompts=9)
    rep = topology.report(store)
    assert rep["n_sessions"] == 8
    assert rep["features"]["agents"]["r"] > 0.5                   # strong positive
    assert rep["features"]["agents"]["significant"] is True
    assert rep["underpowered"] is False


def test_report_underpowered_on_thin_data(store):
    _session(store, "only", agents=3, plan=1, clean_prompts=3, dirty_prompts=1)
    rep = topology.report(store)
    assert rep["underpowered"] is True                            # 1 session → can't conclude


def test_confound_not_flagged_significant(store):
    # REGRESSION (evaluator): a signal that is PURELY a session-length confound must NOT be called
    # significant. Here fan-out == session length and clean-rate rises with length, with zero
    # independent fan-out effect → high RAW r but the length-controlled partial correlation is null.
    for i in range(1, 11):
        _session(store, f"c{i}", agents=i + 1, plan=0, clean_prompts=i, dirty_prompts=1)  # agents == length
    rep = topology.report(store)
    r_raw = rep["features"]["agents"]["r"]
    assert r_raw > 0.5                                            # raw correlation is strong...
    assert topology._significant(r_raw, rep["n_sessions"]) is True  # ...and would pass the OLD raw gate
    assert rep["features"]["agents"]["significant"] is False      # but the confound-controlled gate rejects it
    assert rep["underpowered"] is True                            # so the guard holds
