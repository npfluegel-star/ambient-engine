"""Caller-auth + actuator allowlist (audit follow-up). The two privileged perimeter acts — designating a capability
rewritable, and allowlisting an outward actuator — must require a real server-side authority token, not a caller-
asserted identity string. Both are DEFAULT-DENY."""

import pytest

from ambient import authority
from ambient.store import actuator, rewritable


# --- authority token: default-deny, constant-time, no-fabrication -----------------------------------
def test_no_token_file_means_no_authority(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    assert authority.is_configured() is False
    assert authority.verify("anything") is False
    assert authority.verify(None) is False
    assert authority.verify("") is False


def test_verify_matches_only_the_real_token(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    tok = authority.ensure_token()
    assert len(tok) >= 16
    assert authority.verify(tok) is True
    assert authority.verify(tok + "x") is False
    assert authority.verify("owner") is False          # an asserted identity is NOT the token
    assert authority.verify(tok.upper()) is False       # exact match only


def test_rotate_invalidates_the_old_token(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    old = authority.ensure_token()
    new = authority.rotate()
    assert new != old
    assert authority.verify(old) is False
    assert authority.verify(new) is True


def test_token_file_is_owner_only(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    authority.ensure_token()
    mode = authority.token_path().stat().st_mode & 0o777
    assert mode == 0o600, oct(mode)


# --- designate_rewritable is now privileged ---------------------------------------------------------
def test_designate_rewritable_refused_without_token(store):
    with pytest.raises(PermissionError):
        rewritable.designate(store, "engine/foo", "owner")          # no token -> refused
    with pytest.raises(PermissionError):
        rewritable.designate(store, "engine/foo", "owner", authority_token="not-the-token")
    assert rewritable.is_rewritable(store, "engine/foo") is False   # nothing opened


def test_designate_rewritable_succeeds_with_token(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    tok = authority.ensure_token()
    rewritable.designate(store, "engine/foo", "owner", authority_token=tok)
    assert rewritable.is_rewritable(store, "engine/foo") is True


# --- actuator allowlist: default-empty, privileged, gates the outward gate ---------------------------
def test_actuator_allowlist_defaults_empty_and_deny(store):
    assert actuator.listing(store) == []
    assert actuator.is_allowed(store, "send_email") is False


def test_allow_actuator_requires_token(store):
    with pytest.raises(PermissionError):
        actuator.allow(store, "send_invoice", authority_token="")     # no token
    assert actuator.is_allowed(store, "send_invoice") is False


def test_allow_and_disallow_with_token(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    tok = authority.ensure_token()
    actuator.allow(store, "Send_Invoice", tok, note="AP flow")        # case-normalized
    assert actuator.is_allowed(store, "send_invoice") is True
    with pytest.raises(PermissionError):
        actuator.disallow(store, "send_invoice", authority_token="wrong")
    actuator.disallow(store, "send_invoice", tok)
    assert actuator.is_allowed(store, "send_invoice") is False


# --- the actuator allowlist actually gates reversibility.route's outward-execution path --------------
def test_compensable_outward_stays_approve_before_until_allowlisted(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    from ambient.engine import reversibility as R
    from ambient.store import saga, action_trust
    cls = "delete_document"   # outward + on the compensable verb list
    # register a VERIFIED compensator + a clean earned track record so ONLY the allowlist stands between it and 'monitor'
    saga.register(store, cls, "restore_document")
    saga.mark_verified(store, cls)
    assert R.reversibility(store, cls) == R.COMPENSABLE   # precondition: we're on the outward-executing branch
    for _ in range(40):
        try: action_trust.record_outcome(store, cls, "approved", confidence=0.95)
        except Exception: pass
    # not allowlisted -> must be approve_before (default-deny), regardless of compensator + record
    g1 = R.route(store, cls)
    assert g1["gate"] == "approve_before", g1
    # allowlist it (privileged) -> now it MAY reach monitor (human-on, firing)
    tok = authority.ensure_token()
    actuator.allow(store, cls, tok)
    g2 = R.route(store, cls)
    assert g2["gate"] in ("monitor", "approve_before")   # monitor if metrics clear; never auto; never worse than before
    assert g2["gate"] == "monitor" or "not yet earned" in g2["reason"]


def test_corrupt_non_utf8_token_file_fails_closed(store, tmp_path, monkeypatch):
    # cub-critic finding: a non-UTF-8 token file used to raise UnicodeDecodeError out of verify()/require()
    # (violating "never raises"). It must fail CLOSED to no-authority instead.
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    p = authority.token_path(); p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\xff\xfe" + b"a" * 40)
    assert authority.verify("anything") is False
    assert authority.is_configured() is False
    with pytest.raises(PermissionError):
        authority.require("tok", "act")
