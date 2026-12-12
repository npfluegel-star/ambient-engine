"""Pillar 6 — the quantified autonomy ladder: an action-class earns AUTO only when its own numbers clear every
threshold and it's not on the NEVER-auto list; an undo pushes it back down."""

from ambient.engine import action_autonomy as aa
from ambient.store import action_trust


def _strong(store, cls, n=25):
    for _ in range(n):
        action_trust.record_outcome(store, cls, "approved", confidence=0.95)
    store.commit()


def test_never_list_never_auto_even_with_perfect_record(store):
    _strong(store, "push", n=100)                       # flawless record...
    assert aa.action_autonomy(store, "push")["level"] == "propose"   # ...but NEVER-auto
    assert "NEVER-auto" in aa.action_autonomy(store, "push")["reason"]


def test_never_auto_verb_synonyms_bypass_is_closed(store):
    # the real safety hole: an irreversible action under a SYNONYM label must still be NEVER-auto,
    # even with a flawless record (default-deny by verb, not an exact allowlist).
    # incl. AFFIXED forms that defeated the old \b/lookaround boundaries (evaluator repro): 'repay' / 'repost'.
    for cls in ("git_push", "email_send", "rm", "wire_transfer", "deployment", "publish_post",
                "repay", "repost", "prepay", "resend_invoice"):
        _strong(store, cls, n=100)
        assert aa.action_autonomy(store, cls)["level"] == "propose", f"{cls} must never auto"


def test_thin_data_proposes(store):
    _strong(store, "prioritize_catch", n=5)             # below MIN_PROPOSED
    r = aa.action_autonomy(store, "prioritize_catch")
    assert r["level"] == "propose" and "thin data" in r["reason"]


def test_strong_record_earns_auto(store):
    _strong(store, "prioritize_catch", n=25)
    r = aa.action_autonomy(store, "prioritize_catch")
    assert r["level"] == "auto" and r["metrics"]["accept_rate"] == 1.0


def test_undos_over_threshold_block_auto(store):
    # undo_rate must stay <= 0.05; 2 reversals out of 25 (0.08) crosses it → back to propose.
    _strong(store, "prestage_draft", n=25)
    action_trust.record_outcome(store, "prestage_draft", "undone")
    action_trust.record_outcome(store, "prestage_draft", "undone")
    store.commit()
    r = aa.action_autonomy(store, "prestage_draft")
    assert r["level"] == "propose" and "undo_rate" in r["reason"]


def test_frequent_edits_block_auto(store):
    for _ in range(25):
        action_trust.record_outcome(store, "draft_note", "edited", edit_distance=0.3, confidence=0.9)
    store.commit()
    r = aa.action_autonomy(store, "draft_note")
    assert r["level"] == "propose"                       # high edit_rate + avg_edit_distance
    assert "edit_rate" in r["reason"] or "avg_edit_distance" in r["reason"]


def test_unknown_class_proposes(store):
    # Use the hermetic `store` fixture (tmp AMBIENT_DATA_DIR) like every other test here — NOT db.init()/db.connect(),
    # which hit the REAL default data dir (~/Library/Application Support/Ambient/ambient.sqlite). That real DB is
    # SQLCipher-encrypted on this machine, so opening it raw raised `sqlite3.DatabaseError: file is not a database`
    # and this test failed only in the user's live env (green everywhere else) — a test-isolation bug, not a code bug.
    assert aa.action_autonomy(store, "never_seen_class")["level"] == "propose"
