"""Spool encryption — shared symmetric key + per-line AES-GCM.

The Swift agent encrypts each NDJSON spool line as base64(nonce|ciphertext|tag);
the brain decrypts here. Defense-in-depth on top of agent-side redaction: even
the transient on-disk spool holds no readable capture.

Key: 32 random bytes in `<dataDir>/spool.key` (0600, FileVault-protected). A
0600 key file (rather than the Keychain) avoids cross-process Keychain ACL
prompts for the unsigned dev binary; the brain is the authoritative creator.
"""

from __future__ import annotations

import base64
import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ambient.config import Paths, paths

NONCE_LEN = 12


def key_path(p: Paths | None = None) -> Path:
    return (p or paths()).data_dir / "spool.key"


def get_or_create_key(p: Paths | None = None) -> bytes:
    path = key_path(p)
    try:
        data = path.read_bytes()
        if len(data) == 32:
            return data
    except FileNotFoundError:
        pass
    key = os.urandom(32)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(key)
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    return key


def load_key(p: Paths | None = None) -> bytes | None:
    try:
        data = key_path(p).read_bytes()
        return data if len(data) == 32 else None
    except FileNotFoundError:
        return None


def secure_delete(path: Path) -> None:
    """Overwrite a file with random bytes, then unlink it."""
    try:
        size = path.stat().st_size
        with open(path, "r+b", buffering=0) as f:
            f.write(os.urandom(size))
            f.flush()
            os.fsync(f.fileno())
        path.unlink()
    except OSError:
        pass


def decrypt_line(line: str, key: bytes) -> str | None:
    """Decrypt a base64(nonce|ct|tag) line to plaintext JSON, or None on failure."""
    try:
        blob = base64.b64decode(line, validate=True)
        nonce, ct = blob[:NONCE_LEN], blob[NONCE_LEN:]
        return AESGCM(key).decrypt(nonce, ct, None).decode("utf-8")
    except Exception:  # noqa: BLE001 — any failure => not a valid encrypted line
        return None
