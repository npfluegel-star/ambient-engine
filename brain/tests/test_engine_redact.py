"""engine.redact — GEN-1 'both' evolution: max COVERAGE and bulletproof SAFETY.
Held-out oracle checks: masks every secret kind (recall), keeps ordinary prose / code /
paths / versions / short SHAs (precision), idempotent, and never crashes on any input
(None / non-str / bytes / unicode / pathological)."""

import pytest

from ambient.engine.redact import redact, redact_counts

_SECRETS = [
    # --- kinds carried over from gen-0 ---
    ("here is my key sk-abc123DEF456ghi789JKL012mno345PQR and more", "sk-abc123DEF456ghi789JKL012mno345PQR"),
    ("token=0123456789abcdef0123456789abcdef0123456789", "0123456789abcdef0123456789abcdef"),
    ("AKIAIOSFODNN7EXAMPLE is the access key", "AKIAIOSFODNN7EXAMPLE"),
    ("contact john.doe@example.com for access", "john.doe@example.com"),
    ("password=hunter2SuperSecret! now", "hunter2SuperSecret"),
    ("Authorization: Bearer eyJhbGciOiJIUzI1NiodQssw5c reallylongtokenvalue123456", "eyJhbGciOiJIUzI1NiodQssw5c"),
    # --- NEW gen-1 coverage ---
    # JWT (a.b.c base64url)
    ("id_token eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c done",
     "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"),
    # URL credentials (user:PASSWORD@host) — password must go, host may stay
    ("clone https://alice:s3cr3tPass@github.com/org/repo.git", "s3cr3tPass"),
    ("db dsn postgres://admin:supersecret123@db.internal:5432/app", "supersecret123"),
    # GitHub tokens
    ("export GH=ghp_1234567890abcdefABCDEF1234567890abcd ok", "ghp_1234567890abcdefABCDEF1234567890abcd"),
    ("oauth gho_ABCDEfghij1234567890KLMNOpqrst0987 tail", "gho_ABCDEfghij1234567890KLMNOpqrst0987"),
    ("token github_pat_11ABCDE0Y0abcdefghij_klmnopqrstuvwxyz1234567890 x", "github_pat_11ABCDE0Y0abcdefghij"),
    # Private-key block (multiline)
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA1234\nabcdEFGH+/==\n-----END RSA PRIVATE KEY-----", "MIIEowIBAAKCAQEA1234"),
    ("-----BEGIN PRIVATE KEY-----\nc2VjcmV0a2V5bWF0ZXJpYWw=\n-----END PRIVATE KEY-----", "c2VjcmV0a2V5bWF0ZXJpYWw"),
]

_PROSE = [
    "the meeting is at 3pm on the 15th, room 402",
    "def add(a, b): return a + b  # simple",
    "we shipped 1234 units and revenue was 56789 dollars",
    "the quick brown fox jumps over the lazy dog",
    "version 2.4.1 released, see changelog for details",
    # things that LOOK secretish but must NOT be over-redacted
    "fix landed in commit a1b2c3d, see the diff",              # short git SHA
    "open /usr/local/bin/ambient and edit the config path",    # file path
    "bumped to v12.4.0-rc.1 for the release train",            # version string
    "https://example.com/path?ref=main&page=2 is the link",    # url, no creds
    "ratio 1:2 and time 09:30 and score 3:0 final",            # colons in prose
]


@pytest.mark.parametrize("text,secret", _SECRETS)
def test_masks_each_secret_kind(text, secret):
    out = redact(text)
    assert secret not in out and "«REDACTED" in out


@pytest.mark.parametrize("prose", _PROSE)
def test_does_not_over_redact_ordinary_prose(prose):
    assert redact(prose) == prose


def test_url_cred_keeps_host_visible():
    out = redact("clone https://alice:s3cr3tPass@github.com/org/repo.git")
    assert "s3cr3tPass" not in out
    assert "github.com" in out and "«REDACTED:url_cred»" in out


def test_kind_labels_are_specific():
    assert "«REDACTED:jwt»" in redact("t eyJa.eyJb.SflKxwRJSMeKKF2QT4fwpMeJf36P")
    assert "«REDACTED:github_token»" in redact("ghp_1234567890abcdefABCDEF1234567890abcd")
    assert "«REDACTED:private_key»" in redact("-----BEGIN PRIVATE KEY-----\nabc123\n-----END PRIVATE KEY-----")


@pytest.mark.parametrize("text", [s[0] for s in _SECRETS])
def test_idempotent_all_kinds(text):
    once = redact(text)
    assert redact(once) == once


# ---------------- SAFETY: never crash, coerce everything ----------------

def test_none_becomes_empty_string():
    assert redact(None) == ""


def test_empty_string():
    assert redact("") == ""


@pytest.mark.parametrize("value", [0, 1234, 3.14, True, ["sk-abc"], {"k": "v"}, object()])
def test_non_str_is_coerced_not_crashed(value):
    out = redact(value)               # must not raise
    assert isinstance(out, str)


def test_bytes_are_decoded_and_redacted():
    out = redact(b"token=0123456789abcdef0123456789abcdef0123456789")
    assert isinstance(out, str)
    assert "«REDACTED:secret»" in out and "0123456789abcdef" not in out


def test_bytearray_and_invalid_utf8_do_not_crash():
    assert isinstance(redact(bytearray(b"password=topsecretvalue1")), str)
    assert isinstance(redact(b"\xff\xfe not utf8 password=abc123def456"), str)


def test_unicode_is_safe():
    out = redact("éè unicode 你好 with sk-longtokenABC123456789xyz inside")
    assert "«REDACTED" in out and "你好" in out


def test_no_catastrophic_backtracking_on_pathological_input():
    import time
    payload = "a" * 50000 + " " + "1" * 50000 + ":" * 5000
    start = time.time()
    redact(payload)                  # must return quickly, not hang
    assert time.time() - start < 2.0


class _Boom:
    def __str__(self):
        raise RuntimeError("nope")


def test_last_resort_guard_on_unstringable_object():
    assert redact(_Boom()) == ""     # coercion fails safely, no crash


# --- REGRESSION: snake_case / UPPERCASE embedded marker keywords (cub-critic FAIL, evolution gen-1) ---
# The marker keyword used to require \b on both sides; inside an identifier like
# aws_secret_access_key every neighbour is a word-char (_), so no boundary formed and the
# WHOLE credential slipped through unmasked. The critic reproduced a verbatim AWS-secret leak.
# Fixed by anchoring on the identifier boundary + separator, keyword-as-segment, case-insensitive.
import pytest


@pytest.mark.parametrize("text", [
    "aws_secret_access_key=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",  # the exact critic repro
    "AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",  # UPPERCASE env-var (dominant convention)
    "aws_secret_access_key: wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLE",    # colon separator
    "client_secret=GOCSPX-1a2b3c4d5e6f7g8h9i0jklmnop",                 # Google OAuth client secret
    "DB_PASSWORD=hunter2supersecretvalue",                            # uppercase password
    "REFRESH_TOKEN: abcd1234efgh5678ijkl",                            # token as a snake_case tail
    "myAppApiKey=abcdefgh12345678",                                   # camel/compound api key
])
def test_embedded_marker_keywords_are_masked(text):
    out = redact(text)
    assert "«REDACTED:secret»" in out, f"leaked: {out}"
    # the secret VALUE must be gone
    val = text.split("=", 1)[-1].split(":", 1)[-1].strip().strip('"')
    assert val not in out, f"value survived: {out}"


@pytest.mark.parametrize("text", [
    "server at localhost:8080 is up",           # port, not a secret
    "bumped to version 2.3.1 today",            # version string
    "see src/main/config.py for details",       # file path
    "Authorization: applies to all routes",     # header-name prose, no token keyword after
    "the meeting is at 3pm in room 12",         # plain prose
])
def test_embedded_marker_fix_does_not_over_redact(text):
    assert redact(text) == text                 # unchanged — no false positive


def test_embedded_marker_masking_is_idempotent():
    s = "AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY and DB_PASSWORD=hunter2value"
    once = redact(s)
    assert redact(once) == once
    assert "wJalrXUt" not in once and "hunter2value" not in once


# ---------------- redact_counts: kind -> count of masked secrets ----------------

def test_redact_counts_mixed_kinds():
    text = "contact john.doe@example.com and jane.roe@example.org, key sk-abc123DEF456ghi789JKL012mno345PQR"
    assert redact_counts(text) == {"email": 2, "api_key": 1}


def test_redact_counts_clean_prose_is_empty():
    assert redact_counts("the quick brown fox jumps over the lazy dog") == {}


@pytest.mark.parametrize("value", [None, 1234, 3.14, b"\x00\x01", [1, 2], {"k": "v"}, object()])
def test_redact_counts_non_str_never_crashes(value):
    out = redact_counts(value)               # must not raise
    assert isinstance(out, dict)


def test_redact_counts_empty_string_is_empty():
    assert redact_counts("") == {}


def test_redact_counts_only_includes_kinds_present():
    out = redact_counts("password=hunter2SuperSecret! and Bearer eyJlongenoughtokenvalue123456789")
    assert out == {"secret": 1, "token": 1}
    for kind in ("url_cred", "jwt", "github_token", "email", "aws_key", "api_key", "private_key"):
        assert kind not in out


def test_redact_counts_multiple_kinds_at_once():
    text = (
        "clone https://alice:s3cr3tPass@github.com/org/repo.git "
        "export GH=ghp_1234567890abcdefABCDEF1234567890abcd "
        "contact john.doe@example.com"
    )
    out = redact_counts(text)
    assert out == {"url_cred": 1, "github_token": 1, "email": 1}


def test_redact_counts_matches_redact_marker_count():
    text = "a@b.com c@d.com sk-abc123DEF456ghi789JKL012mno345PQR plain prose here"
    out = redact_counts(text)
    redacted = redact(text)
    for kind, n in out.items():
        assert redacted.count(f"«REDACTED:{kind}»") == n


def test_redact_counts_never_raises_on_unstringable_object():
    class _Boom:
        def __str__(self):
            raise RuntimeError("nope")

    assert redact_counts(_Boom()) == {}
