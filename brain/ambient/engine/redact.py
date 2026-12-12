from __future__ import annotations
import re

# Fast-path gate: a secret always carries at least one of these signals, so plain
# prose skips the (bounded) regex entirely. "-----" catches PEM private-key blocks
# that contain no @:=digit; every other kind (sk-, hex, AWS, jwt, github, url creds,
# email, bearer, marker=value) carries an @ : = or digit.
_SECRETISH = re.compile(r"[@:=0-9]|-----")

# One linear pass, leftmost-then-first-alternative wins. Every branch is linear (no
# nested quantifiers) so there is no catastrophic backtracking. Ordered most-specific
# → most-generic so the greedy hex/api_key catch never pre-empts a structured secret
# (jwt/github/url-cred) sitting at the same position.
_PATTERN = re.compile(
    r"""
    (?P<pk>-----BEGIN[A-Z ]*PRIVATE[ ]KEY-----[\s\S]*?-----END[A-Z ]*PRIVATE[ ]KEY-----)
  | (?P<mk>(?<![A-Za-z0-9_-])[A-Za-z0-9_-]*
           (?i:password|passwd|pwd|api[_-]?key|secret|access[_-]?token|auth[_-]?token|token)
           [A-Za-z0-9_-]*
         \s*[:=]\s*["']?)(?P<mkval>[^\s"',;]+)
  | (?P<url>://[^\s:/@]+:)(?P<urlval>[^@\s/]+)(?=@)
  | (?P<br>\bBearer\s+)(?P<brval>[A-Za-z0-9._\-]{12,})
  | (?P<jwt>\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\b)
  | (?P<gh>\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b)
  | (?P<email>\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b)
  | (?P<aws>\bA(?:KIA|SIA|GPA|IDA|ROA|IPA|NPA|NVA)[0-9A-Z]{12,}\b)
  | (?P<key>\b(?:sk|pk|rk|xox[baprs])[-_][A-Za-z0-9\-_]{16,}\b
          | \b(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{32,}\b)
    """,
    re.VERBOSE,
)


def _repl(m):
    if m.group("pk") is not None:     return "«REDACTED:private_key»"
    if m.group("mkval") is not None:  return m.group("mk") + "«REDACTED:secret»"
    if m.group("urlval") is not None: return m.group("url") + "«REDACTED:url_cred»"
    if m.group("brval") is not None:  return m.group("br") + "«REDACTED:token»"
    if m.group("jwt") is not None:    return "«REDACTED:jwt»"
    if m.group("gh") is not None:     return "«REDACTED:github_token»"
    if m.group("email") is not None:  return "«REDACTED:email»"
    if m.group("aws") is not None:    return "«REDACTED:aws_key»"
    if m.group("key") is not None:    return "«REDACTED:api_key»"
    return m.group(0)


def _coerce(text) -> str:
    """Never crash on the input. None→"", bytes→utf-8(replace), anything else→str()."""
    if text is None:
        return ""
    if isinstance(text, str):
        return text
    if isinstance(text, (bytes, bytearray, memoryview)):
        try:
            return bytes(text).decode("utf-8", "replace")
        except Exception:
            return str(text)
    try:
        return str(text)
    except Exception:
        return ""


def redact(text) -> str:
    text = _coerce(text)
    if not text or _SECRETISH.search(text) is None:
        return text
    try:
        return _PATTERN.sub(_repl, text)
    except Exception:
        # Last-resort guard: redaction must never raise. Fail closed to a marker
        # rather than leak the raw (possibly secret-bearing) input.
        return "«REDACTED:error»"


_KIND_RE = re.compile(r"«REDACTED:([a-z_]+)»")


def redact_counts(text) -> dict:
    """Map each secret KIND to how many secrets of that kind would be masked in
    `text`. Kinds are exactly whatever «REDACTED:kind» markers `_repl` emits
    (secret, url_cred, token, jwt, github_token, email, aws_key, api_key,
    private_key). Only kinds with count >= 1 are included; clean text -> {}.

    Reuses the existing _PATTERN / _repl detection machinery unchanged — this
    never reimplements secret detection, it only tallies what _repl already
    classifies. Never raises: any non-str input (None/int/bytes/list/object/...)
    is coerced via _coerce and, on any unexpected failure, fails closed to {}.
    """
    try:
        text = _coerce(text)
        if not text or _SECRETISH.search(text) is None:
            return {}
        counts: dict = {}
        for m in _PATTERN.finditer(text):
            marker = _repl(m)
            km = _KIND_RE.search(marker)
            if km is None:
                continue
            kind = km.group(1)
            counts[kind] = counts.get(kind, 0) + 1
        return counts
    except Exception:
        # Fail closed: a counting bug must never crash the caller.
        return {}
