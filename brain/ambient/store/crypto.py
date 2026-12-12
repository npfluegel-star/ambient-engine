"""SQLCipher encryption layer (best-effort).

If a working `sqlcipher3` is importable AND an encryption key exists for the data
dir, the store is opened encrypted, decrypted in-process (FTS + vector search
still work). Otherwise the brain falls back to plain SQLite on FileVault.

The key is a 64-char hex string in `<dataDir>/db.key` (0600) — data-dir-scoped so
separate data dirs (e.g. tests) never collide on a single global key. A one-time
migration imports a key previously stored in the Keychain.
"""

from __future__ import annotations

import os
import secrets

from ambient.config import Paths, paths

_active = False


def _module():
    try:
        import sqlcipher3  # type: ignore

        return sqlcipher3
    except ImportError:
        try:
            from pysqlcipher3 import dbapi2  # type: ignore

            return dbapi2
        except ImportError:
            return None


def available() -> bool:
    return _module() is not None


def active() -> bool:
    """Whether the most recent connection was opened encrypted."""
    return _active


def _set_active(value: bool) -> None:
    global _active
    _active = value


def _key_file(p: Paths | None = None):
    return (p or paths()).data_dir / "db.key"


def _write_key(hexkey: str, p: Paths | None = None) -> None:
    path = _key_file(p)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(hexkey)
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def load_key(p: Paths | None = None) -> str | None:
    try:
        s = _key_file(p).read_text().strip()
        return s if len(s) == 64 else None
    except FileNotFoundError:
        return None


def key_present(p: Paths | None = None) -> bool:
    return load_key(p) is not None


def get_or_create_key(p: Paths | None = None) -> str:
    k = load_key(p)
    if k:
        return k
    k = secrets.token_hex(32)  # 256-bit
    _write_key(k, p)
    return k


def delete_key(p: Paths | None = None) -> None:
    _key_file(p).unlink(missing_ok=True)


def connect_encrypted(db_path: str, p: Paths | None = None):
    """Open an encrypted connection, or None if unavailable / no key / wrong key."""
    m = _module()
    key = load_key(p)
    if m is None or key is None:
        return None
    try:
        conn = m.connect(db_path, isolation_level=None)
        conn.row_factory = m.Row
        conn.execute(f"PRAGMA key = \"x'{key}'\"")
        conn.execute("SELECT count(*) FROM sqlite_master")  # verify key/file
        return conn
    except Exception:  # noqa: BLE001 — any failure => caller falls back
        return None


def encrypt_db(db_path: str, p: Paths | None = None) -> None:
    """Migrate a plaintext DB to encrypted in place via sqlcipher_export."""
    m = _module()
    if m is None:
        raise RuntimeError("SQLCipher not available")
    key = get_or_create_key(p)
    enc_path = db_path + ".enc"
    conn = m.connect(db_path)  # opened plaintext (no key)
    conn.execute("ATTACH DATABASE ? AS enc KEY ?", (enc_path, f"x'{key}'"))
    conn.execute("SELECT sqlcipher_export('enc')")
    conn.execute("DETACH DATABASE enc")
    conn.close()
    os.replace(enc_path, db_path)


def decrypt_db(db_path: str, p: Paths | None = None) -> None:
    """Migrate an encrypted DB back to plaintext, then forget the key."""
    conn = connect_encrypted(db_path, p)
    if conn is None:
        raise RuntimeError("cannot open encrypted DB (no key / unavailable)")
    plain_path = db_path + ".plain"
    conn.execute("ATTACH DATABASE ? AS plain KEY ''", (plain_path,))
    conn.execute("SELECT sqlcipher_export('plain')")
    conn.execute("DETACH DATABASE plain")
    conn.close()
    os.replace(plain_path, db_path)
    delete_key(p)
