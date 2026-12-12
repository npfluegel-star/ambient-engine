import sqlite3

import pytest

from ambient.config import Paths
from ambient.store import db


@pytest.fixture(autouse=True)
def _no_ollama(monkeypatch):
    """Disable Ollama in tests by default — fast + deterministic regardless of
    whether a real Ollama is running on this machine."""
    from ambient.llm import ollama_client

    monkeypatch.setattr(ollama_client, "OLLAMA_HOST", "http://127.0.0.1:1")
    ollama_client.reset_cache()
    yield
    ollama_client.reset_cache()


@pytest.fixture()
def store(tmp_path, monkeypatch) -> sqlite3.Connection:
    """A fresh initialised store in a temp data dir, yielding an open connection."""
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    p = Paths(tmp_path).ensure()
    db.init(p)
    conn = db.connect(p)
    yield conn
    conn.close()
