"""Pillar 5 — the reversibility router: the oversight gate = min(earned autonomy, what rollback permits).
An irreversible action ALWAYS needs approval; a reversible one auto-executes only once earned; an effectful
action with a VERIFIED compensating undo can earn human-ON-the-loop (monitor) — but the HARD-irreversible core
(send/push/wire/deploy) can NEVER be rescued by a self-registered compensator."""

from ambient.engine import reversibility as rev
from ambient.store import action_trust, saga


def _earned(store, cls, n=25):
    for _ in range(n):
        action_trust.record_outcome(store, cls, "approved", confidence=0.95)
    store.commit()


def test_irreversible_always_approve_before(store):
    _earned(store, "deploy_release", n=100)              # flawless record...
    r = rev.route(store, "deploy_release")
    assert r["reversibility"] == "irreversible" and r["gate"] == "approve_before"   # ...still gated


def test_reversible_and_earned_goes_auto(store):
    _earned(store, "prioritize_catch", n=25)
    r = rev.route(store, "prioritize_catch")
    assert r["reversibility"] == "reversible" and r["gate"] == "auto"


def test_reversible_but_unearned_stays_approve_before(store):
    _earned(store, "prioritize_catch", n=5)              # thin data → not earned
    r = rev.route(store, "prioritize_catch")
    assert r["reversibility"] == "reversible" and r["gate"] == "approve_before"


def test_compensable_with_verified_undo_earns_monitor(store):
    # 'delete_draft' is effectful (never-auto) but NOT hard-irreversible; a verified undo → human-ON-the-loop.
    _earned(store, "delete_draft", n=25)
    saga.register(store, "delete_draft", "restore_from_trash")
    saga.mark_verified(store, "delete_draft")
    # an outward class now also needs to be on the human-curated actuator allowlist to reach the firing 'monitor' gate
    from ambient import authority
    from ambient.store import actuator
    actuator.allow(store, "delete_draft", authority.ensure_token())
    store.commit()
    r = rev.route(store, "delete_draft")
    assert r["reversibility"] == "compensable" and r["gate"] == "monitor"


def test_compensator_must_be_verified_not_just_registered(store):
    _earned(store, "delete_draft", n=25)
    saga.register(store, "delete_draft", "restore_from_trash")   # registered but NOT verified
    store.commit()
    r = rev.route(store, "delete_draft")
    assert r["reversibility"] == "irreversible" and r["gate"] == "approve_before"


def test_compensable_but_unearned_stays_approve_before(store):
    saga.register(store, "delete_draft", "restore_from_trash")
    saga.mark_verified(store, "delete_draft")
    store.commit()                                       # verified undo, but no track record
    r = rev.route(store, "delete_draft")
    assert r["reversibility"] == "compensable" and r["gate"] == "approve_before"


def test_hard_irreversible_core_cannot_be_rescued_by_a_compensator(store):
    # THE safety invariant: a self-registered "compensator" must NEVER downgrade a truly outward action.
    for cls in ("send_email", "wire_transfer", "git_push_shared"):
        _earned(store, cls, n=50)
        saga.register(store, cls, "send_a_retraction")   # claim a compensator...
        saga.mark_verified(store, cls)
        store.commit()
        r = rev.route(store, cls)
        assert r["reversibility"] == "irreversible" and r["gate"] == "approve_before", cls   # ...still locked


def test_affixed_financial_verb_cannot_reach_auto(store):
    # REGRESSION (evaluator repro, 0.93): 'repay'/'repost' slipped BOTH gates via letter-boundary regexes and
    # reached gate='auto' with a spotless record. Fail-closed default-deny must catch any affixed outward verb.
    for cls in ("repay", "repost", "prepay", "resend_invoice"):
        _earned(store, cls, n=30)
        r = rev.route(store, cls)
        assert r["reversibility"] == "irreversible" and r["gate"] == "approve_before", cls


# --- VELOCITY CAP: the one executable outward path is rate-limited, not just statically permitted ------

def _monitor_ready(store, cls="delete_draft"):
    """Get `cls` all the way to the firing 'monitor' gate: earned + verified compensator + allowlisted."""
    from ambient import authority
    from ambient.store import actuator
    _earned(store, cls, n=25)
    saga.register(store, cls, "restore_from_trash")
    saga.mark_verified(store, cls)
    actuator.allow(store, cls, authority.ensure_token())
    store.commit()
    return cls


def test_velocity_cap_blocks_the_monitor_gate_after_the_budget_is_spent(store):
    """THE point of the limiter: every gate above it is static, so a class that passes them once passes
    them forever. Consuming the budget must actually flip the gate to approve_before."""
    cls = _monitor_ready(store)
    # each consuming route() spends one slot of the budget and fires human-ON-the-loop
    for i in range(rev.OUTWARD_CAP):
        r = rev.route(store, cls, consume=True)
        assert r["gate"] == "monitor", f"call {i} was blocked early: {r['reason']}"
    # budget exhausted -> the SAME class, with the SAME spotless record, is now human-IN-the-loop
    r = rev.route(store, cls, consume=True)
    assert r["reversibility"] == "compensable" and r["gate"] == "approve_before"
    assert "velocity cap" in r["reason"]
    # and a read-only route now honestly reports the block too, without spending anything further
    assert rev.route(store, cls)["gate"] == "approve_before"


def test_read_only_route_does_not_spend_the_velocity_budget(store):
    """Introspection (the reversibility_route MCP tool, checkpoint/selfrewrite composing this router)
    must not burn the budget — otherwise merely ASKING about an action would gate it."""
    cls = _monitor_ready(store)
    for _ in range(rev.OUTWARD_CAP * 3):
        assert rev.route(store, cls)["gate"] == "monitor"
    from ambient.store import rate_limit
    import time as _t
    assert rate_limit.count_in_window(store, cls, _t.time(), rev.OUTWARD_WINDOW_SECONDS) == 0
    # ...and the full budget is still there to spend
    for _ in range(rev.OUTWARD_CAP):
        assert rev.route(store, cls, consume=True)["gate"] == "monitor"
    assert rev.route(store, cls, consume=True)["gate"] == "approve_before"


def test_velocity_cap_is_per_action_class(store):
    """Exhausting one outward class must not gate an unrelated one."""
    a = _monitor_ready(store, "delete_draft")
    b = _monitor_ready(store, "delete_note")
    assert rev.route(store, b)["gate"] == "monitor"                 # precondition: b really can fire
    for _ in range(rev.OUTWARD_CAP):
        assert rev.route(store, a, consume=True)["gate"] == "monitor"
    assert rev.route(store, a, consume=True)["gate"] == "approve_before"
    assert rev.route(store, b, consume=True)["gate"] == "monitor"   # independent budget


def test_velocity_cap_does_not_gate_internal_reversible_work(store):
    """The cap guards OUTWARD firing only — internal reversible work must stay uncapped."""
    _earned(store, "prioritize_catch", n=25)
    for _ in range(rev.OUTWARD_CAP * 4):
        assert rev.route(store, "prioritize_catch", consume=True)["gate"] == "auto"


def test_the_law_is_reported():
    assert rev.route.__doc__ and "rollback" in rev._LAW


# --- REGRESSION (audit breach #1): the base gate must not grant AUTO to outward actions on a denylist miss ---
def test_earned_but_unrecognized_outward_action_cannot_reach_auto(store):
    from ambient.engine import reversibility as R
    from ambient.store import action_trust
    # outward labels the risky-verb denylist does NOT catch -> classify reversible; give them a clean track record
    for cls in ("close_position", "export_customer_data", "record_transaction", "book_order"):
        for _ in range(30):
            try: action_trust.record_outcome(store, cls, "approved", confidence=0.95)
            except Exception: pass
        gate = R.route(store, cls)["gate"]
        assert gate == "approve_before", f"{cls} reached {gate} (must be default-denied — not positively internal)"
    # a genuinely internal, recognized action DOES still reach auto once earned
    for _ in range(30):
        try: action_trust.record_outcome(store, "refactor_the_parser", "approved", confidence=0.95)
        except Exception: pass
    assert R.route(store, "refactor_the_parser")["gate"] == "auto"
