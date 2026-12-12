"""Authority token — the server-side proof that a privileged, human-perimeter act was authorized by the user.

The audit found the security-critical MCP tools (designate a capability rewritable; allow an outward actuator to
auto-execute) trusted a caller-supplied free-text identity string ('designated_by="owner"'). That is no auth at all:
an autonomous loop or a prompt-injected session can type "owner" as easily as anyone. The decision must rest on
something the automated flow does NOT control.

This module holds a secret token in a 0600 file inside the (0700) data dir. A privileged act must PRESENT the token;
the server compares it constant-time to the file. The identity string becomes audit metadata; the TOKEN is the gate.
Default-DENY: no token file, or an empty/means-nothing token, → not authorized. The user creates the token deliberately
(`ambient authority-token`) and only he (or a wrapper he trusts) hands it to a call — a loop that was never given it
cannot self-authorize.

HONEST LIMIT: this is LOCAL single-user integrity, not cryptographic multi-party auth. A process running as the user can
read the token file; the guarantee is that authority no longer flows from an ASSERTED string in a tool argument, and
that an automated flow must be *given* the secret rather than inventing it — raising the bar from "type a word" to
"deliberately possess an out-of-band secret," and leaving an audit trail. Model-free; no third-party deps.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

from ambient.config import paths as _paths

_TOKEN_FILENAME = "authority.token"
_MIN_LEN = 16   # a token shorter than this is treated as unset/garbage — never authorizes


def token_path(paths=None) -> Path:
    p = paths or _paths()
    return p.data_dir / _TOKEN_FILENAME


def is_configured(paths=None) -> bool:
    """True iff a usable authority token exists on disk."""
    try:
        return len(_read(paths)) >= _MIN_LEN
    except Exception:
        return False


def _read(paths=None) -> str:
    # Total by design: verify()/is_configured() promise "never raises", so ANY read failure — missing file, a dir,
    # perms, or a corrupted non-UTF-8 token file (UnicodeDecodeError) — must fail CLOSED to "" (no authority), never
    # propagate. (A garbage token file can only be written by the account owner; failing closed is the safe response.)
    try:
        return token_path(paths).read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001 — fail-closed on any read error is the security-correct behavior here
        return ""


def ensure_token(paths=None) -> str:
    """Return the existing token, creating a fresh random one (0600) if none exists. Used by the CLI so the user can
    reveal/establish it. Never overwrites an existing token."""
    existing = _read(paths)
    if len(existing) >= _MIN_LEN:
        return existing
    return _write_new(paths)


def rotate(paths=None) -> str:
    """Replace the token with a fresh random one (invalidates the old). A deliberate human act."""
    return _write_new(paths)


def _write_new(paths=None) -> str:
    p = token_path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    # write with owner-only perms from creation (avoid a race where it's briefly world-readable)
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, token.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(p, 0o600)
    return token


def verify(token: str | None, paths=None) -> bool:
    """DEFAULT-DENY constant-time check. False if: no token file, an unset/short stored token, or a missing/empty/
    non-matching presented token. Never raises."""
    presented = (token or "").strip()
    if len(presented) < _MIN_LEN:
        return False
    stored = _read(paths)
    if len(stored) < _MIN_LEN:
        return False
    return secrets.compare_digest(presented, stored)


def require(token: str | None, action: str, paths=None) -> None:
    """Raise PermissionError unless `token` authorizes. Use at every privileged perimeter act (fail-closed)."""
    if not verify(token, paths):
        raise PermissionError(
            f"'{action}' requires a valid authority token — refused (default-deny). "
            "Establish/reveal it with `ambient authority-token`; a privileged act cannot be self-authorized "
            "by an asserted identity string.")
