"""Track A: structured draft → human-certify → clean taste oracle. Legacy mined rows stay out."""

import pytest

from ambient.store import judgments


def _draft(store, **kw):
    base = {"kind": "rebuild", "situation": "the 3-layer adapter is fighting us",
            "rejected": "keep patching the adapter", "chosen": "scrap it, rebuild flat",
            "why": "going 3 steps back puts us 10 forward"}
    base.update(kw)
    return judgments.draft(store, base)


def test_draft_lands_in_queue_not_oracle(store):
    jid = _draft(store)
    assert jid
    drafts = judgments.list_drafts(store)
    assert len(drafts) == 1 and drafts[0]["rejected"] and drafts[0]["why"]
    assert judgments.certified(store) == []          # not certified yet → not in the oracle


def test_certify_moves_draft_to_oracle(store):
    jid = _draft(store)
    assert judgments.certify(store, jid, "certify") is True
    assert judgments.list_drafts(store) == []        # left the queue
    oracle = judgments.certified(store)
    assert len(oracle) == 1 and oracle[0]["id"] == jid and oracle[0]["certified_at"]


def test_certify_with_edits_fixes_reconstruction(store):
    jid = _draft(store)
    judgments.certify(store, jid, "certify", edits={"why": "the real reason, corrected"})
    assert judgments.certified(store)[0]["why"] == "the real reason, corrected"


def test_discard_removes_from_both(store):
    jid = _draft(store)
    assert judgments.certify(store, jid, "discard") is True
    assert judgments.list_drafts(store) == [] and judgments.certified(store) == []


def test_legacy_mined_excluded_from_queue_and_oracle(store):
    # the 57-style regex-mined rows must never appear as drafts or as clean gold
    judgments.insert(store, {"kind": "correction", "provenance": "mined", "confidence": 0.45,
                             "steer": "use the existing util", "dedup_key": "m1"})
    _draft(store)
    assert len(judgments.list_drafts(store)) == 1    # only the structured draft
    assert judgments.certified(store) == []


def test_draft_validation(store):
    with pytest.raises(ValueError):
        judgments.draft(store, {"kind": "bogus", "chosen": "x"})
    with pytest.raises(ValueError):
        judgments.draft(store, {"kind": "taste", "chosen": ""})


def test_draft_dedups_same_moment(store):
    jid1 = _draft(store, session_id="s1")
    jid2 = _draft(store, session_id="s1")            # identical chosen+rejected in same session
    assert jid1 and jid2 is None                     # second is a dedup no-op
