"""Tests for redact_report — built on top of the (speculative) redact_counts.

These tests monkeypatch `redact_counts` in `ambient.engine.redact_report` so
they pass identically whether the real `redact_counts` has landed in
`ambient.engine.redact` yet or not.
"""
from ambient.engine import redact_report as rr


def test_no_secrets_for_empty_counts(monkeypatch):
    monkeypatch.setattr(rr, "redact_counts", lambda text: {})
    assert rr.redact_report("clean text") == "no secrets found"


def test_no_secrets_for_empty_text(monkeypatch):
    monkeypatch.setattr(rr, "redact_counts", lambda text: {})
    assert rr.redact_report("") == "no secrets found"


def test_summarizes_counts_ordered_by_count_desc_then_kind(monkeypatch):
    monkeypatch.setattr(rr, "redact_counts", lambda text: {"email": 2, "api_key": 1})
    assert rr.redact_report("x") == "3 secrets masked: 2 email, 1 api_key"


def test_ties_broken_alphabetically_by_kind(monkeypatch):
    monkeypatch.setattr(rr, "redact_counts", lambda text: {"token": 1, "api_key": 1, "aws_key": 1})
    assert rr.redact_report("x") == "3 secrets masked: 1 api_key, 1 aws_key, 1 token"


def test_singular_secret_noun(monkeypatch):
    monkeypatch.setattr(rr, "redact_counts", lambda text: {"api_key": 1})
    assert rr.redact_report("x") == "1 secret masked: 1 api_key"


def test_is_single_line(monkeypatch):
    monkeypatch.setattr(rr, "redact_counts", lambda text: {"email": 2, "api_key": 1, "aws_key": 3})
    assert "\n" not in rr.redact_report("x")


def test_never_crashes_on_non_str_input(monkeypatch):
    monkeypatch.setattr(rr, "redact_counts", lambda text: {})
    assert rr.redact_report(None) == "no secrets found"
    assert rr.redact_report(12345) == "no secrets found"
    assert rr.redact_report([1, 2, 3]) == "no secrets found"
    assert rr.redact_report({"a": 1}) == "no secrets found"


def test_never_crashes_when_redact_counts_raises(monkeypatch):
    def boom(text):
        raise RuntimeError("boom")
    monkeypatch.setattr(rr, "redact_counts", boom)
    assert rr.redact_report("anything") == "no secrets found"


def test_never_crashes_when_redact_counts_returns_bad_type(monkeypatch):
    monkeypatch.setattr(rr, "redact_counts", lambda text: "not a dict")
    assert rr.redact_report("x") == "no secrets found"

    monkeypatch.setattr(rr, "redact_counts", lambda text: None)
    assert rr.redact_report("x") == "no secrets found"


def test_ignores_non_positive_or_uncoercible_counts(monkeypatch):
    monkeypatch.setattr(rr, "redact_counts", lambda text: {"email": 0, "api_key": -1, "token": "bad"})
    assert rr.redact_report("x") == "no secrets found"

    monkeypatch.setattr(rr, "redact_counts", lambda text: {"email": 2, "junk": "nope"})
    assert rr.redact_report("x") == "2 secrets masked: 2 email"


def test_falls_back_to_stub_when_redact_counts_missing():
    """With the default (possibly stubbed) redact_counts, real or clean text never crashes."""
    result = rr.redact_report("just some ordinary text with no secrets")
    assert isinstance(result, str)
    assert "\n" not in result


def test_end_to_end_with_real_redact_counts():
    """No stub: exercise the REAL redact_counts wire so a broken connection (e.g. always
    returning 'no secrets found') is caught — the isolated stubbed tests miss this."""
    out = rr.redact_report("password=hunter2SuperSecretValue and email a@b.com")
    assert out != "no secrets found"
    assert "email" in out and "secret" in out          # both real kinds surfaced from real detection
    assert "hunter2SuperSecretValue" not in out        # the raw secret value never appears in the report
    # a genuinely clean string still reports clean via the real path
    assert rr.redact_report("lunch at noon, deck in slides") == "no secrets found"
