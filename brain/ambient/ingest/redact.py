"""Scrub secret + (optionally) PII patterns from captured text before storage.

Two tiers:
  - SECRETS (always scrubbed when redaction is on): cards (Luhn), SSNs, API keys,
    private keys, JWTs, passwords-in-URLs, long opaque tokens/numbers.
  - PII (scrubbed when redact_pii is on): emails, phone numbers, IBANs — useful
    as context but sensitive, so separately toggleable.

Applied at ingest (after normalize, before insert); also mirrored agent-side so
raw secrets never reach the spool either.
"""

from __future__ import annotations

import re
from typing import Any

REPLACEMENT = "[REDACTED]"

# --- secrets ---
_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_AWS = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_OPENAI = re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b")
_SLACK = re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")
_GITHUB = re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")
_PRIVKEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----")
_PRIVKEY_TRUNC = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")
_URL_CREDS = re.compile(r"([a-z][a-z0-9+.\-]*://)[^\s:@/]+:[^\s:@/]+@")
_LONGNUM = re.compile(r"\b\d{12,}\b")
_TOKEN = re.compile(r"\b[A-Za-z0-9_\-]{32,}\b")
_CARD = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")

# --- PII ---
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_PHONE = re.compile(r"(?<!\d)(?:\+?\d{1,2}[ .\-])?\(?\d{3}\)?[ .\-]\d{3}[ .\-]\d{4}(?!\d)")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")


def _luhn_ok(s: str) -> bool:
    digits = [int(c) for c in s if c.isdigit()]
    if not 13 <= len(digits) <= 19:
        return False
    total, parity = 0, len(digits) % 2
    for i, d in enumerate(digits):
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def redact(text: str | None, pii: bool = True) -> str | None:
    if not text:
        return text
    text = _PRIVKEY.sub(REPLACEMENT, text)
    text = _PRIVKEY_TRUNC.sub(REPLACEMENT, text)
    text = _URL_CREDS.sub(r"\1" + REPLACEMENT + "@", text)
    text = _CARD.sub(lambda m: REPLACEMENT if _luhn_ok(m.group()) else m.group(), text)
    for pat in (_SSN, _AWS, _OPENAI, _SLACK, _GITHUB, _JWT, _LONGNUM, _TOKEN):
        text = pat.sub(REPLACEMENT, text)
    if pii:
        for pat in (_EMAIL, _IBAN, _PHONE):
            text = pat.sub(REPLACEMENT, text)
    return text


def redact_event(ev: dict[str, Any], pii: bool = True) -> dict[str, Any]:
    ev["text"] = redact(ev.get("text"), pii=pii)
    ev["window_title"] = redact(ev.get("window_title"), pii=pii)
    return ev
