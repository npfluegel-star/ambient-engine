"""Decision journal: store correctness, the propose-only triggers, and calibration."""

from datetime import timedelta

from ambient.engine import triggers
from ambient.ingest.normalize import normalize
from ambient.store import decisions, events
from ambient.store.queries import iso_z, utc_now

NOW = utc_now()


def test_record_validates_enum(store):
    assert decisions.record(store, "Acme", "pass", "too early") == 1
    assert decisions.record(store, "Gamma", "INVEST") == 1     # enum is case-insensitive
    assert decisions.record(store, "Beta", "nonsense") == 0    # invalid enum → rejected
    assert decisions.record(store, "", "pass") == 0            # empty company → rejected
    store.commit()
    assert decisions.decided_companies(store) == {"Acme", "Gamma"}


def test_record_dedups_exact_duplicate(store):
    ts = iso_z(NOW)
    for _ in range(2):                                          # same company+decision+ts
        store.execute("INSERT OR IGNORE INTO decisions(company,decision,source,created_at) "
                      "VALUES ('Acme','pass','manual',?)", (ts,))
    store.commit()
    assert store.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 1


def test_record_outcome_fills_slot(store):
    decisions.record(store, "Acme", "pass", source="manual")
    store.commit()
    did = store.execute("SELECT id FROM decisions WHERE company='Acme'").fetchone()[0]
    assert decisions.record_outcome(store, did, "raised a strong Series A", was_right=False)
    store.commit()
    row = store.execute("SELECT outcome, was_right FROM decisions WHERE id=?", (did,)).fetchone()
    assert row["outcome"].startswith("raised") and row["was_right"] == 0


def test_due_for_review_windows_on_age(store):
    # backdate an un-reviewed decision to 120 days ago → due; a fresh one → not due
    store.execute("INSERT INTO decisions(company, decision, source, created_at) "
                  "VALUES ('Old','pass','manual',?)", (iso_z(NOW - timedelta(days=120)),))
    decisions.record(store, "Fresh", "invest")
    store.commit()
    due = {d["company"] for d in decisions.due_for_review(store)}
    assert "Old" in due and "Fresh" not in due


def test_calibration_stats_hit_rate(store):
    for co, right in (("A", 1), ("B", 1), ("C", 0)):
        store.execute("INSERT INTO decisions(company,decision,source,outcome,was_right) "
                      "VALUES (?,?,?,?,?)", (co, "pass", "manual", "x", right))
    store.commit()
    stats = decisions.calibration_stats(store)
    assert stats["pass"]["n"] == 3 and stats["pass"]["right"] == 2
    assert stats["pass"]["hit_rate"] == round(2 / 3, 3)


# ── triggers (propose-only — the brain NEVER writes a decisions row) ──────────────
# NB: v2 dropped the reactive decision_prompt trigger (it fired on any deep-then-quiet
# entity, mostly noise). decision_review — resurfacing a logged call to score it — stays.
def test_decision_review_fires_for_due_decision(store):
    store.execute("INSERT INTO decisions(company, decision, rationale, source, created_at) "
                  "VALUES ('Acme','pass','too early','manual',?)",
                  (iso_z(NOW - timedelta(days=120)),))
    store.commit()
    # Pin mid-day Pacific: the trigger is gated on the morning briefing hour, so a bare utc_now() made this
    # test fail whenever the suite ran early in the Pacific morning.
    cids = triggers.scan_decision_review(store, NOW.replace(hour=20, minute=0))
    assert len(cids) == 1
    row = store.execute("SELECT trigger, suggested_prompt FROM catches WHERE catch_id=?",
                        (cids[0],)).fetchone()
    assert row["trigger"] == "decision_review"
    assert "record_decision_outcome" in row["suggested_prompt"]      # the write-back seam
