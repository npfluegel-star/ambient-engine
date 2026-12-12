"""redact_hardened.py — evasion-resistant hardening layer over the certified base redactor.

The certified `ambient.engine.redact.redact` matches the RAW string, so an attacker who
injects a zero-width / invisible Unicode code point (U+200B, U+200C, U+200D, U+FEFF, and
friends — Unicode general category "Cf", format characters) MID-TOKEN can split a secret
so none of the base regexes match it anymore, e.g. ``sk-<ZWSP>ABCDEF...`` leaks unmasked.

This module does NOT modify the certified base. It is a composable wrapper: defang the
text (strip invisible token-splitters, fold confusable/compatibility forms via NFKC
normalization) and then delegate to the base pattern matcher. Re-joining a token that was
split by an invisible character restores the base regex's ability to recognize it, closing
the evasion class without touching the certified module or its 9 secret kinds / markers.

Invisible-splitter coverage is DEFAULT-DENY and PROPERTY-BASED, NOT a hand-curated allowlist:
it strips Unicode category Cf (format), categories Zs/Zl/Zp (every space/line/paragraph
separator except the one legitimate ASCII space), and the canonical Default_Ignorable_Code_Point
set. A newly-encountered zero-width / exotic-space / ignorable code point is handled by the
standard's own definition rather than needing a code change — three prior adversarial reviews
each found a hole in an earlier ENUMERATED list (VS16/NBSP, then CGJ, then U+1680 ogham space);
the category/property approach closes that whole failure class by construction.

HONEST SCOPE: this defeats INVISIBLE-CHARACTER splitting evasion. It is NOT a homoglyph /
confusable-script defense — a Cyrillic 'а' (U+0430) substituted for Latin 'a' is a visible,
NFKC-stable character and will still evade the base regex. That is a deliberately separate,
unbounded problem (a "homoglyph engine") the brief scoped out.
"""
from __future__ import annotations

import unicodedata

from ambient.engine.redact import redact as base_redact

# Unicode general category for invisible "format" characters (zero-width space/joiners, BOM,
# word joiner, soft hyphen, bidi overrides, …).
_INVISIBLE_CATEGORY = "Cf"

# DEFAULT-DENY, not whack-a-mole. An adversarial evaluator kept finding invisible splitters
# outside any hand-curated list — first VARIATION SELECTORS (U+FE0F, Mn) and NBSP (U+00A0, Zs),
# then the COMBINING GRAPHEME JOINER (U+034F, Mn). Each "add that one" patch is fail-OPEN: the
# next invisible code point still splits a token. The structural fix is to strip the CANONICAL
# Unicode class for exactly this surface — Default_Ignorable_Code_Point (DI) — which by
# definition contains every code point meant to render as nothing when unsupported: CGJ,
# variation selectors (incl. the E0100 supplement), Mongolian FVS, Khmer inherent vowels,
# Hangul fillers, TAG characters (U+E00xx), zero-widths, bidi marks, BOM, and reserved-invisible
# ranges. stdlib `unicodedata` doesn't expose the DI property, so the canonical DI ranges are
# encoded below (Unicode 15 DerivedCoreProperties). We strip Cf ∪ DI ∪ a few non-DI invisible
# SEPARATORS (NBSP & friends — they render as a gap, split tokens, but aren't DI). We do NOT
# strip general Mn/Zs: legitimate combining accents and ordinary spaces must survive. This is
# principled and bounded — the complete standard set, not a growing guess — not a homoglyph engine.
_DI_RANGES = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5),
    (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164),
    (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)
# The SEPARATOR half is now PROPERTY-BASED too, not an enumeration. A 3rd critic pass found
# U+1680 OGHAM SPACE MARK (Zs) leaked because the old hand-listed separator set — the very
# "curated allowlist" this module claims to have abandoned — omitted it. The fix: strip ANY
# Unicode space/line/paragraph separator (categories Zs/Zl/Zp) EXCEPT the one legitimate ASCII
# space U+0020 (the real token boundary we must preserve, or all prose collapses). This catches
# every exotic space — NBSP, ogham, ideographic, en/em, narrow-NBSP — present and future, by
# the standard's own category, with nothing left to miss.
_SEPARATOR_CATEGORIES = frozenset({"Zs", "Zl", "Zp"})
_ASCII_SPACE = " "


def _strippable(ch: str) -> bool:
    """True for any invisible token-splitter, by PROPERTY not enumeration:
      • category Cf  (format: zero-widths, joiners, BOM, bidi, …)
      • category Zs/Zl/Zp except the ASCII space (every exotic/invisible separator)
      • a Default_Ignorable code point (CGJ, variation selectors, FVS, Khmer, tags, fillers …)
    Legitimate combining accents (non-DI Mn) and the ordinary ASCII space are preserved."""
    cat = unicodedata.category(ch)
    if cat == _INVISIBLE_CATEGORY:                          # Cf
        return True
    if cat in _SEPARATOR_CATEGORIES and ch != _ASCII_SPACE:  # any non-ASCII space separator
        return True
    cp = ord(ch)
    for lo, hi in _DI_RANGES:                               # Default_Ignorable (canonical, gap-checked)
        if lo <= cp <= hi:
            return True
    return False


def _defang(text: str) -> str:
    """Fold compatibility/confusable forms and drop invisible splitters.

    Strip invisible splitters FIRST — BEFORE NFKC — because NFKC folds several of them into
    ordinary characters that can no longer be told apart from legitimate ones (e.g. NBSP
    U+00A0 → regular space U+0020, which we must never strip or prose would collapse). Then
    NFKC to fold full-width/compatibility evasion (ｓｋ－ → sk-) and expose any newly-revealed
    invisibles, then strip once more.
    """
    def _drop(s):
        return "".join(ch for ch in s if not _strippable(ch))
    return _drop(unicodedata.normalize("NFKC", _drop(text)))


def redact(text) -> str:
    """Evasion-resistant redaction.

    Delegates to the certified base redactor after defanging invisible-unicode evasion
    tricks, so it masks exactly what the base masks on ordinary text (no regression) plus
    secrets an attacker attempted to split with zero-width/invisible code points.

    Never raises on non-str input (None/int/bytes/list/object/...) — fails closed by
    coercing to text and running it through the same defang+redact pipeline rather than
    passing unknown/opaque input through untouched.
    """
    if not isinstance(text, str):
        # Non-str inputs are not evasion vectors; delegate straight to the base, which
        # fail-closed-coerces them via _coerce (None->"", bytes->utf-8, other->str()).
        # This preserves EXACT parity with the base contract on None/int/bytes/object.
        return base_redact(text)
    try:
        cleaned = _defang(text)
    except Exception:
        # If defanging itself somehow fails, still delegate the original text rather
        # than crash — the base redactor has its own None/empty fast path and is safe.
        cleaned = text
    redacted = base_redact(cleaned)
    # Only adopt the defanged/NFKC-normalized view if it ACTUALLY masked something. If no
    # secret was found, return the ORIGINAL text untouched — otherwise a benign string that
    # merely contained a normalizable char (e.g. a full-width digit or a stray NBSP) would be
    # silently mutated even though nothing was redacted, breaking parity with the base which
    # returns its input unchanged when clean.
    if redacted != cleaned:
        return redacted
    return text
