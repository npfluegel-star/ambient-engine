import base64
import json
import os

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ambient import spoolcrypto
from ambient.config import Paths
from ambient.ingest.tailer import SpoolTailer
from ambient.store import db, events


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    p = Paths(tmp_path).ensure()
    db.init(p)
    conn = db.connect(p)
    yield p, conn
    conn.close()


def _encrypt(line: str, key: bytes) -> str:
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, line.encode(), None)
    return base64.b64encode(nonce + ct).decode()


def _event_json(i: int) -> str:
    return json.dumps({
        "id": f"0190a1b2-c3d4-7e5f-8a9b-0000000003{i:02d}",
        "ts": "2026-06-24T17:00:00Z", "type": "keystroke",
        "app": "com.x", "app_name": "X", "window_title": "t", "text": "hello",
    })


def test_key_create_and_perms(env):
    p, _ = env
    key = spoolcrypto.get_or_create_key(p)
    assert len(key) == 32
    assert spoolcrypto.load_key(p) == key
    assert oct(spoolcrypto.key_path(p).stat().st_mode)[-3:] == "600"


def test_decrypt_roundtrip_and_plaintext_backcompat(env):
    p, conn = env
    key = spoolcrypto.get_or_create_key(p)
    spool = p.spool_dir / "events-20260624.ndjson"
    with spool.open("w") as f:
        f.write(_encrypt(_event_json(1), key) + "\n")  # encrypted
        f.write(_event_json(2) + "\n")                 # plaintext (old format)
    n = SpoolTailer(p).process_available(conn)
    assert n == 2
    assert events.count(conn) == 2


def test_undecryptable_line_skipped(env):
    p, conn = env
    spoolcrypto.get_or_create_key(p)
    spool = p.spool_dir / "events-20260624.ndjson"
    spool.write_text("bm90LWVuY3J5cHRlZA==\n")  # base64 but not valid ciphertext
    assert SpoolTailer(p).process_available(conn) == 0


def test_secure_delete_of_rotated_file(env):
    p, conn = env
    key = spoolcrypto.get_or_create_key(p)
    old = p.spool_dir / "events-20260624.ndjson"
    new = p.spool_dir / "events-20260625.ndjson"
    old.write_text(_encrypt(_event_json(1), key) + "\n")
    new.write_text(_encrypt(_event_json(2), key) + "\n")
    SpoolTailer(p).process_available(conn)
    assert not old.exists()   # old fully-consumed file wiped
    assert new.exists()       # current file kept
    assert events.count(conn) == 2
