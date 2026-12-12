from ambient.ingest.redact import redact, redact_event


def test_redacts_cards_and_long_numbers():
    assert redact("pay 4111111111111111 now") == "pay [REDACTED] now"
    # Space-separated card caught via Luhn.
    assert redact("card 4111 1111 1111 1111 ok") == "card [REDACTED] ok"
    # Any 12+ digit run is scrubbed regardless of Luhn (safer).
    assert redact("acct 999999999999999") == "acct [REDACTED]"
    # Phone-length numbers are preserved (useful context, not sensitive).
    assert redact("call 4155551234") == "call 4155551234"


def test_redacts_ssn():
    assert redact("ssn 123-45-6789") == "ssn [REDACTED]"


def test_redacts_api_keys():
    assert redact("key sk-abcdefghijklmnopqrstuvwx") == "key [REDACTED]"
    assert redact("AKIAIOSFODNN7EXAMPLE here") == "[REDACTED] here"
    assert redact("token ghp_0123456789abcdefghijABCDEFGHIJ01") == "token [REDACTED]"


def test_leaves_normal_text():
    s = "Draft the Acme follow-up about the Series A term sheet"
    assert redact(s) == s


def test_redact_event_covers_text_and_title():
    ev = {"text": "card 4111111111111111", "window_title": "ssn 123-45-6789"}
    redact_event(ev)
    assert ev["text"] == "card [REDACTED]"
    assert ev["window_title"] == "ssn [REDACTED]"


def test_handles_none():
    assert redact(None) is None
    ev = {"text": None, "window_title": None}
    redact_event(ev)
    assert ev["text"] is None


def test_redacts_private_key_and_jwt():
    assert redact("-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----") \
        == "[REDACTED]"
    jwt = "eyJhbGciOi.eyJzdWIiOiI.SflKxwRJSM"
    assert redact(f"token {jwt}") == "token [REDACTED]"


def test_redacts_url_credentials():
    assert redact("clone https://user:secretpw@github.com/x") == \
        "clone https://[REDACTED]@github.com/x"


def test_pii_toggle():
    s = "email jane@acme.com call 415-555-1234"
    assert "jane@acme.com" not in redact(s, pii=True)
    assert "[REDACTED]" in redact(s, pii=True)
    # PII off keeps emails/phones (useful context).
    assert "jane@acme.com" in redact(s, pii=False)
    assert "415-555-1234" in redact(s, pii=False)


def test_redacts_iban():
    assert redact("acct GB82WEST12345698765432") == "acct [REDACTED]"
