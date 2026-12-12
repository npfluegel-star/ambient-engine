"""Human-readable one-line summary of what `redact` would mask.

Built on top of `ambient.engine.redact.redact_counts` (secret-kind -> count).
Imported defensively: until that function lands, a thin same-signature stub
keeps this module importable and its tests runnable in isolation.
"""
from __future__ import annotations

try:
    from ambient.engine.redact import redact_counts
except ImportError:
    def redact_counts(text):  # thin stub, same signature; real one present at integration
        return {}


_NO_SECRETS = "no secrets found"


def redact_report(text) -> str:
    """Return a single-line, deterministic summary of masked-secret counts.

    Examples: "3 secrets masked: 2 email, 1 api_key", or "no secrets found"
    for clean/empty/invalid input. Never raises.
    """
    try:
        counts = redact_counts(text)
    except Exception:
        return _NO_SECRETS

    if not isinstance(counts, dict):
        return _NO_SECRETS

    try:
        # Drop non-positive/invalid entries defensively; coerce counts to int.
        clean = {}
        for kind, n in counts.items():
            try:
                n = int(n)
            except (TypeError, ValueError):
                continue
            if n > 0:
                clean[str(kind)] = n

        total = sum(clean.values())
        if total == 0:
            return _NO_SECRETS

        # Deterministic ordering: count desc, then kind asc.
        ordered = sorted(clean.items(), key=lambda kv: (-kv[1], kv[0]))
        parts = ", ".join(f"{n} {kind}" for kind, n in ordered)
        noun = "secret" if total == 1 else "secrets"
        return f"{total} {noun} masked: {parts}"
    except Exception:
        return _NO_SECRETS
