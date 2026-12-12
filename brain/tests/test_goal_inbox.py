"""Phase 2 of the Autonomous Loop — the auto-proposed goal inbox + its APPROVAL gate. Auto-generated goals must not
enter the loop without a human greenlight, and that greenlight requires the authority token (an autonomous flow can't
self-approve). Dedup keeps settled ideas from re-surfacing."""

import pytest

from ambient import authority
from ambient.engine import propose_goals
from ambient.store import goal_inbox as gi


def test_propose_and_list_pending(store):
    gi.propose(store, "friction", "friction:x", "Automate x", "seen 5x", 9.0)
    gi.propose(store, "ceiling", "ceiling:fan-out", "Frontier: fan out", None, 3.0)
    pend = gi.pending(store)
    assert len(pend) == 2 and pend[0]["title"] == "Automate x"      # score-ordered


def test_dedup_refreshes_pending_but_never_resurfaces_settled(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    gid = gi.propose(store, "friction", "friction:x", "Automate x", None, 5.0)
    # same ref while pending → refresh (same row)
    assert gi.propose(store, "friction", "friction:x", "Automate x (better)", None, 8.0) == gid
    # reject it, then a re-propose must be suppressed (don't nag with a settled idea)
    gi.reject(store, gid, "not worth it")
    assert gi.propose(store, "friction", "friction:x", "Automate x", None, 8.0) is None
    assert gi.pending(store) == []


def test_approve_requires_authority_token(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    gid = gi.propose(store, "friction", "friction:x", "Automate x", None, 5.0)
    with pytest.raises(PermissionError):
        gi.approve(store, gid, "")                                   # no token → refused
    with pytest.raises(PermissionError):
        gi.approve(store, gid, "not-the-token")
    assert gi.get(store, gid)["status"] == "pending"                # still not approved


def test_approve_with_token_promotes(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    gid = gi.propose(store, "friction", "friction:x", "Automate x", None, 5.0)
    g = gi.approve(store, gid, authority.ensure_token())
    assert g["status"] == "approved" and gi.get(store, gid)["status"] == "approved"
    gi.mark_promoted(store, gid, "run-123")
    assert gi.get(store, gid)["run_id"] == "run-123"


def test_reject_needs_no_token(store):
    gid = gi.propose(store, "manual", "manual:y", "do y", None, 1.0)
    gi.reject(store, gid)                                            # saying NO is always allowed
    assert gi.get(store, gid)["status"] == "rejected"


def test_double_approve_is_rejected(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    gid = gi.propose(store, "friction", "friction:x", "x", None, 1.0)
    tok = authority.ensure_token()
    gi.approve(store, gid, tok)
    with pytest.raises(ValueError):
        gi.approve(store, gid, tok)                                 # already approved


def test_proposer_is_fail_open_per_source(store, monkeypatch):
    # a broken source must not sink the others — force friction to raise, expect ceiling/violation still run
    from ambient.engine import friction
    monkeypatch.setattr(friction, "scan", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    out = propose_goals.propose(store)
    assert "error" in str(out["proposed"]["friction"])              # friction errored
    assert out["proposed"]["ceiling"] == 0 or isinstance(out["proposed"]["ceiling"], int)   # others still ran


def test_source_ref_normalized_so_case_space_variants_dedup(store):
    # critic queue-hygiene: a rejected nag must not resurface under a re-cased / re-spaced ref
    gid = gi.propose(store, "ceiling", "ceiling:Fan  Out", "x", None, 1.0)
    gi.reject(store, gid)
    assert gi.propose(store, "ceiling", "ceiling:fan out", "x", None, 1.0) is None   # same normalized ref → suppressed
    assert gi.pending(store) == []


def test_approved_unpromoted_returns_approved_with_no_run_id(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    gid = gi.propose(store, "friction", "friction:x", "Automate x", "seen 5x", 5.0)
    tok = authority.ensure_token()
    gi.approve(store, gid, tok)
    out = gi.approved_unpromoted(store)
    assert len(out) == 1
    g = out[0]
    # same shape as pending()
    assert set(g.keys()) == {"id", "source", "source_ref", "title", "detail", "score", "status"}
    assert g["id"] == gid and g["status"] == "approved" and g["title"] == "Automate x"


def test_approved_unpromoted_excludes_once_promoted(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    gid = gi.propose(store, "friction", "friction:x", "Automate x", None, 5.0)
    tok = authority.ensure_token()
    gi.approve(store, gid, tok)
    assert len(gi.approved_unpromoted(store)) == 1
    gi.mark_promoted(store, gid, "run-123")                          # promoted → run_id set
    assert gi.approved_unpromoted(store) == []


def test_approved_unpromoted_excludes_pending_goal(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    gi.propose(store, "friction", "friction:x", "Automate x", None, 5.0)   # never approved
    assert gi.approved_unpromoted(store) == []


def test_approved_unpromoted_excludes_rejected_goal(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    gid = gi.propose(store, "manual", "manual:y", "do y", None, 5.0)
    gi.reject(store, gid)
    assert gi.approved_unpromoted(store) == []


def test_approved_unpromoted_ordered_by_score_desc(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    tok = authority.ensure_token()
    low = gi.propose(store, "friction", "friction:low", "low", None, 1.0)
    high = gi.propose(store, "friction", "friction:high", "high", None, 9.0)
    mid = gi.propose(store, "friction", "friction:mid", "mid", None, 5.0)
    for gid in (low, high, mid):
        gi.approve(store, gid, tok)
    out = gi.approved_unpromoted(store)
    assert [g["id"] for g in out] == [high, mid, low]


def test_approved_unpromoted_respects_top_cap(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    tok = authority.ensure_token()
    for i in range(5):
        gid = gi.propose(store, "friction", f"friction:{i}", f"g{i}", None, float(i))
        gi.approve(store, gid, tok)
    assert len(gi.approved_unpromoted(store, top=2)) == 2
