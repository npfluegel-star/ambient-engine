"""Keychain-backed secret storage (OAuth tokens / caches).

Values are opaque strings (e.g. a serialized MSAL cache or Google creds JSON).
Stored via `keyring`, which uses the macOS Keychain. Never written to disk in
plaintext.
"""

from __future__ import annotations

import os

SERVICE = "ambient"   # the DEFAULT (work-tenant/main) context's keychain service — unchanged.

# `keyring` is imported lazily so the always-on brain runs even when the
# optional connector deps aren't installed; it's only needed once a calendar
# is actually connected.


def _service() -> str:
    """The keychain service for the ACTIVE context (Pillar 1 hard wall). Default context → 'ambient' (unchanged);
    a named context → 'ambient.<context>', a DISTINCT keychain namespace. A process bound to a named context can
    only ever name 'ambient.<context>' items, so it cannot retrieve another context's secrets (e.g. The work tenant's
    'ambient'/'ms_cache') even by asking — the item does not exist under its service. Mirrors config.context()."""
    ctx = os.environ.get("AMBIENT_CONTEXT", "").strip().lower()
    ctx = "".join(c for c in ctx if c.isalnum() or c in "-_")[:40]
    return f"{SERVICE}.{ctx}" if ctx else SERVICE


def save(account: str, value: str) -> None:
    import keyring

    keyring.set_password(_service(), account, value)


def load(account: str) -> str | None:
    import keyring

    return keyring.get_password(_service(), account)


def delete(account: str) -> None:
    import keyring

    try:
        keyring.delete_password(_service(), account)
    except keyring.errors.PasswordDeleteError:
        pass
