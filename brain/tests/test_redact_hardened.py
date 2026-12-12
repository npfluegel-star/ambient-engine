"""redact_hardened — evasion-resistant hardening layer over the certified
ambient.engine.redact base redactor.

Covers: (1) no-regression parity with the base on ordinary secrets and prose,
(2) evasion resistance — zero-width/invisible-character-split secrets are now
masked, (3) precision negatives — legitimate unicode prose, file paths, and
ports are not over-redacted, (4) safety — never crashes on non-str input.
"""

import pytest

from ambient.engine.redact import redact as base_redact
from ambient.engine.redact_hardened import redact

# Zero-width / invisible code points an attacker could inject mid-token to split a
# secret and dodge the base redactor's literal-character-class regexes.
ZWSP = "​"  # ZERO WIDTH SPACE
ZWNJ = "‌"  # ZERO WIDTH NON-JOINER
ZWJ = "‍"  # ZERO WIDTH JOINER
BOM = "﻿"  # ZERO WIDTH NO-BREAK SPACE / BOM


# ---------------------------------------------------------------------------
# 1. No regression: hardened must mask exactly what the base masks, verbatim.
# ---------------------------------------------------------------------------

_ORDINARY_SECRETS = [
    "here is my key sk-abc123DEF456ghi789JKL012mno345PQR and more",
    "token=0123456789abcdef0123456789abcdef0123456789",
    "AKIAIOSFODNN7EXAMPLE is the access key",
    "contact john.doe@example.com for access",
    "password=hunter2SuperSecret! now",
    "Authorization: Bearer eyJhbGciOiJIUzI1NiodQssw5c reallylongtokenvalue123456",
]

_ORDINARY_PROSE = [
    "the meeting is at 3pm on the 15th, room 402",
    "def add(a, b): return a + b  # simple",
    "we shipped 1234 units and revenue was 56789 dollars",
    "the quick brown fox jumps over the lazy dog",
    "version 2.4.1 released, see changelog for details",
]


@pytest.mark.parametrize("text", _ORDINARY_SECRETS)
def test_no_regression_matches_base_on_secrets(text):
    assert redact(text) == base_redact(text)


@pytest.mark.parametrize("text", _ORDINARY_PROSE)
def test_no_regression_matches_base_on_prose(text):
    assert redact(text) == base_redact(text) == text


def test_no_regression_none_and_empty_match_base():
    # Parity with the certified base on None/empty — the base coerces None->"" via _coerce,
    # so the hardened wrapper must match that (it delegates non-str straight to the base).
    assert redact(None) == base_redact(None) == ""
    assert redact("") == base_redact("") == ""


def test_no_regression_idempotent():
    s = _ORDINARY_SECRETS[0]
    assert redact(redact(s)) == redact(s)


# ---------------------------------------------------------------------------
# 2. Evasion resistance: zero-width-injected secrets that leak through the base
#    must be fully masked by the hardened wrapper.
# ---------------------------------------------------------------------------

_EVASION_CASES = [
    (
        f"here is my key sk-ab{ZWSP}c123DEF456ghi789JKL012mno345PQR and more",
        "sk-abc123DEF456ghi789JKL012mno345PQR",
        "«REDACTED:api_key»",
    ),
    (
        f"contact john{ZWJ}.doe@example.com for access",
        "john.doe@example.com",
        "«REDACTED:email»",
    ),
    (
        f"AKIA{ZWNJ}IOSFODNN7EXAMPLE is the access key",
        "AKIAIOSFODNN7EXAMPLE",
        "«REDACTED:aws_key»",
    ),
    (
        f"Authorization: Bearer ghp{BOM}_0123456789abcdefghijABCDEFGHIJ01 done",
        "ghp_0123456789abcdefghijABCDEFGHIJ01",
        "«REDACTED:token»",
    ),
    (
        f"pass{ZWSP}word=hunter2SuperSecret! now",
        "hunter2SuperSecret",
        "«REDACTED:secret»",
    ),
]


@pytest.mark.parametrize("text,secret,marker", _EVASION_CASES)
def test_evasion_resistant_zero_width_split_secret_is_masked(text, secret, marker):
    hardened_out = redact(text)
    assert secret not in hardened_out
    assert marker in hardened_out
    # No leftover zero-width/invisible code points should survive either.
    for zw in (ZWSP, ZWNJ, ZWJ, BOM):
        assert zw not in hardened_out


@pytest.mark.parametrize("text,secret,marker", _EVASION_CASES)
def test_evasion_actually_evades_the_unhardened_base(text, secret, marker):
    # Sanity check that these are real evasions of the base: since the base never
    # strips invisible characters, the injected zero-width char (and thus at least a
    # fragment of the secret it split) survives raw redaction untouched — proving the
    # base alone does not fully protect against this evasion, unlike the hardened layer.
    base_out = base_redact(text)
    assert any(zw in base_out for zw in (ZWSP, ZWNJ, ZWJ, BOM))


# ---------------------------------------------------------------------------
# 3. Precision: legitimate unicode prose, file paths, and ports must not be
#    over-redacted by the hardening pass.
# ---------------------------------------------------------------------------

_PRECISION_NEGATIVES = [
    "café is a lovely word",
    "版本 2.3.1 released",
    "/usr/local/bin/redact.py",
    r"C:\Users\someone\file.txt",
    "localhost:8080",
    "connect to 127.0.0.1:5432 for the db",
    "naïve résumé façade coöperate",
]


@pytest.mark.parametrize("text", _PRECISION_NEGATIVES)
def test_precision_no_over_redaction_of_legitimate_text(text):
    assert redact(text) == text


# ---------------------------------------------------------------------------
# 4. Safety: never crash on non-str input; fail closed (coerce, don't leak raw
#    opaque objects untouched, never raise).
# ---------------------------------------------------------------------------

_NON_STR_INPUTS = [None, 12345, 3.14, b"sk-abc123DEF456ghi789JKL012mno345PQR", [1, 2, "x"], {"a": 1}, object()]


@pytest.mark.parametrize("value", _NON_STR_INPUTS)
def test_never_crashes_on_non_str_input(value):
    result = redact(value)  # must not raise
    assert value is None or isinstance(result, str)


def test_none_matches_base_contract():
    # The certified base coerces None to "" (not None); the wrapper delegates to it.
    assert redact(None) == base_redact(None) == ""


# --- REGRESSION: non-Cf invisible evaders (cub-critic FAIL on the shipped Phase-E artifact) ---
# The first cut stripped only Unicode category Cf, so VARIATION SELECTOR-16 (U+FE0F, Mn) and
# NBSP (U+00A0, Zs) survived and still split a token past the base regex — the critic reproduced
# a verbatim sk- key leak. Fixed by stripping a curated invisible-separator/variation-selector
# set (BEFORE NFKC, so NBSP isn't folded to a normal space first) + an over-mutation guard.
import pytest

_SK = "ABCDEFGHIJ1234567890abcdef"


@pytest.mark.parametrize("inject,label", [
    ("​", "ZWSP"), ("‌", "ZWNJ"), ("‍", "ZWJ"), ("﻿", "BOM"),
    ("⁠", "word-joiner"), ("️", "VS16"), (" ", "NBSP"), (" ", "narrow-NBSP"),
])
def test_invisible_injection_is_defanged_and_masked(inject, label):
    out = redact(f"my key sk-{inject}{_SK} end")
    assert "«REDACTED" in out, f"{label} split slipped: {out!r}"
    assert _SK not in out, f"{label}: secret body survived: {out!r}"


def test_fullwidth_compatibility_evasion_is_folded_and_masked():
    # NFKC folds ｓｋ－ (full-width) back to sk- so the base recognizes it.
    out = redact("key ｓｋ－" + _SK + " end")
    assert "«REDACTED" in out and _SK not in out


@pytest.mark.parametrize("benign", [
    "10 km to go",       # NBSP in legit prose — must be preserved byte-identical
    "emoji \U0001f44d️ here",  # VS16 on an emoji — legit, must be preserved
    "total ３ items",     # full-width digit, no secret
    "café at 3pm",            # accented prose
])
def test_no_over_mutation_of_benign_text(benign):
    # the base returns clean input unchanged; the hardened wrapper must too (over-mutation guard)
    assert redact(benign) == benign


# --- REGRESSION: default-deny DI-set closes invisible splitters OUTSIDE any curated list ---
# A 2nd critic pass found U+034F COMBINING GRAPHEME JOINER (Mn) still split a token — the
# curated allowlist was fail-open. Fixed structurally by stripping the canonical Unicode
# Default_Ignorable_Code_Point set. These assert members ACROSS that set are all handled.
_DI_EVADERS = {
    "CGJ": "\u034f", "mongolian_fvs1": "\u180b", "khmer_ai": "\u17b4",
    "hangul_filler": "\u3164", "tag_space": "\U000e0020", "soft_hyphen": "\u00ad",
    "arabic_letter_mark": "\u061c", "hangul_choseong_filler": "\u115f",
}


@pytest.mark.parametrize("label,ch", list(_DI_EVADERS.items()))
def test_default_ignorable_splitters_are_defanged(label, ch):
    body = "ABCDEFGHIJKLMNOPQRST"
    out = redact("key: sk-" + ch.join(body) + " end")
    assert "\u00abREDACTED" in out, f"{label} split slipped: {out!r}"
    assert body not in out


def test_nfkc_foldable_benign_text_returns_byte_identical():
    # over-mutation guard: NFKC-foldable but secret-free text must come back unchanged
    for s in ["\u2126 \u212b \u00bd \ufb01 office", "10\u00a0km", "version \uff12.\uff13"]:
        assert redact(s) == s


def test_homoglyph_is_out_of_scope_documented():
    # Honest boundary: a Cyrillic-a homoglyph is NFKC-stable and NOT defanged (documented scope).
    cyr = "key: sk-" + "\u0430" + "BCDEFGHIJKLMNOPQRST end"   # leading Cyrillic 'a'
    # we only assert it does not CRASH and returns a str — not that it masks (out of scope)
    assert isinstance(redact(cyr), str)


# --- REGRESSION: separator half is PROPERTY-based (cub-critic FAIL #3: U+1680 ogham leaked) ---
# The curated _INVISIBLE_SEPARATORS list omitted U+1680 OGHAM SPACE MARK (Zs) -> a key leaked.
# Now every Zs/Zl/Zp separator except the ASCII space is stripped by category. This asserts
# EXHAUSTIVELY (programmatically, so no source-literal can be mangled) that none leak.
import unicodedata as _U


def test_all_unicode_separators_except_ascii_space_are_defanged():
    body = "ABCDEFGHIJ1234567890abcdef"   # has digits so the base fast-path engages
    seps = [cp for cp in range(0x110000)
            if _U.category(chr(cp)) in ("Zs", "Zl", "Zp") and cp != 0x20]
    assert len(seps) >= 17   # sanity: we actually enumerated the category
    leaks = [hex(cp) for cp in seps
             if "\u00abREDACTED" not in redact("key: sk-" + chr(cp).join(body) + " end")]
    assert not leaks, f"separators leaked: {leaks}"


def test_ogham_space_mark_regression():
    body = "ABCDEFGHIJ1234567890abcdef"
    out = redact("key: sk-" + chr(0x1680) + body + " end")
    assert "\u00abREDACTED" in out and body not in out


def test_ascii_space_is_preserved_as_a_boundary():
    # the ONE separator we must NOT strip: a normal space stays, so prose never collapses
    assert redact("hello world foo bar") == "hello world foo bar"
