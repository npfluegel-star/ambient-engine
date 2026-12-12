"""Autonomy ladder: earned-trust gating, the rung actions, and reversible undo."""

import json

from ambient import config
from ambient.engine import autonomy


def _settings(enabled=True, ceiling=3):
    s = config.Settings()
    s.autonomy_enabled = enabled
    s.autonomy_ceiling = ceiling
    return s


def _prec(acted, total, trigger="briefing"):
    return {trigger: {"acted": acted, "total": total,
                      "precision": round(acted / total, 3) if total else None}}


def _catch(store, cid, status="new", relevance=None, trigger="briefing",
           entity_id=None, payload=None):
    store.execute(
        "INSERT INTO catches (catch_id,trigger,status,relevance,entity_id,dedup_key,payload) "
        "VALUES (?,?,?,?,?,?,?)",
        (cid, trigger, status, relevance, entity_id, f"d:{cid}",
         json.dumps(payload or {})))
    store.commit()


# ── trust gating ──────────────────────────────────────────────────────────────────
def test_trust_rung_zero_on_thin_data(store, monkeypatch):
    monkeypatch.setattr(autonomy.learn, "precision", lambda c, recent_n=None: _prec(2, 3))  # < MIN_RESOLVED
    assert autonomy.trust_rung(store) == 0


def test_trust_rung_one_when_acted_rate_ok(store, monkeypatch):
    monkeypatch.setattr(autonomy.learn, "precision", lambda c, recent_n=None: _prec(10, 22))  # 0.45
    from ambient.engine import twineval
    monkeypatch.setattr(twineval, "is_promoted", lambda c: False)             # gates rung 2
    assert autonomy.trust_rung(store) == 1


def test_trust_rung_three_when_proven(store, monkeypatch):
    monkeypatch.setattr(autonomy.learn, "precision", lambda c, recent_n=None: _prec(18, 22))  # 0.82
    monkeypatch.setattr(autonomy.learn, "distill_summary", lambda c: {"total": 60})
    from ambient.engine import twineval
    monkeypatch.setattr(twineval, "is_promoted", lambda c: True)
    assert autonomy.trust_rung(store) == 3


def test_recent_undo_penalty_drops_a_rung(store, monkeypatch):
    monkeypatch.setattr(autonomy.learn, "precision", lambda c, recent_n=None: _prec(10, 22))
    from ambient.engine import twineval
    monkeypatch.setattr(twineval, "is_promoted", lambda c: False)
    # log 10 actions, 5 undone → undo-rate 0.5 > 0.2 → rung 1 drops to 0
    for i in range(10):
        store.execute("INSERT INTO autonomy_log(rung,action,undone) VALUES (1,'prioritize',?)",
                      (1 if i < 5 else 0,))
    store.commit()
    assert autonomy.trust_rung(store) == 0


def test_effective_rung_off_and_clamped(store, monkeypatch):
    monkeypatch.setattr(autonomy, "trust_rung", lambda c: 3)
    assert autonomy.effective_rung(store, _settings(enabled=False)) == 0      # disabled
    assert autonomy.effective_rung(store, _settings(ceiling=1)) == 1          # clamped to ceiling


# ── actions + undo ──────────────────────────────────────────────────────────────
def test_default_settings_is_noop(store, monkeypatch):
    monkeypatch.setattr(autonomy, "trust_rung", lambda c: 3)
    _catch(store, "c1", relevance=None)
    assert autonomy.run_pass(store, config.Settings()) == []                  # ceiling 0
    assert store.execute("SELECT COUNT(*) FROM autonomy_log").fetchone()[0] == 0


def test_rung1_prioritizes_and_is_undoable(store, monkeypatch):
    monkeypatch.setattr(autonomy, "trust_rung", lambda c: 1)
    monkeypatch.setattr(autonomy.learn, "precision", lambda c, recent_n=None: _prec(9, 10))  # ≥ MIN_SAMPLES
    _catch(store, "c1", relevance=None, trigger="briefing")
    acted = autonomy.run_pass(store, _settings(ceiling=1))
    assert len(acted) == 1 and acted[0]["action"] == "prioritize"
    assert store.execute("SELECT relevance FROM catches WHERE catch_id='c1'").fetchone()[0] == 0.9
    # undo restores NULL
    assert autonomy.undo(store, acted[0]["log_id"]) is True
    assert store.execute("SELECT relevance FROM catches WHERE catch_id='c1'").fetchone()[0] is None
    assert store.execute("SELECT undone FROM autonomy_log WHERE id=?",
                         (acted[0]["log_id"],)).fetchone()[0] == 1


def test_rung3_dismisses_only_below_floor_and_undo_restores(store, monkeypatch):
    monkeypatch.setattr(autonomy, "trust_rung", lambda c: 3)
    monkeypatch.setattr(autonomy.learn, "precision", lambda c, recent_n=None: {})            # no prioritize work
    _catch(store, "noise", relevance=0.05)        # below floor → dismissed
    _catch(store, "keep", relevance=0.8)          # above floor → untouched
    acted = autonomy.run_pass(store, _settings(ceiling=3))
    dismisses = [a for a in acted if a["action"] == "dismiss"]
    assert len(dismisses) == 1 and dismisses[0]["catch_id"] == "noise"
    assert store.execute("SELECT status FROM catches WHERE catch_id='noise'").fetchone()[0] == "dismissed"
    assert store.execute("SELECT status FROM catches WHERE catch_id='keep'").fetchone()[0] == "new"
    autonomy.undo(store, dismisses[0]["log_id"])  # re-surfaces the wrongly-hidden catch
    assert store.execute("SELECT status FROM catches WHERE catch_id='noise'").fetchone()[0] == "new"
