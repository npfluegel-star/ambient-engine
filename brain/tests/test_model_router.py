"""The tiered local-model router: per-call model + keep_alive, and a `reason()`
wrapper that maps task tier → model. Captures the outgoing POST body via a stub."""

import pytest

from ambient import config
from ambient.llm import ollama_client


class _Resp:
    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return {"response": "ok"}


@pytest.fixture()
def captured(monkeypatch, tmp_path):
    """Force Ollama 'available' and capture the JSON body of the next generate POST."""
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))   # sandbox the lock file
    box = {}
    monkeypatch.setattr(ollama_client, "available", lambda *a, **k: True)
    monkeypatch.setattr(ollama_client.memory, "available_ram_gb", lambda: 100.0)  # ample → guard passes

    def fake_post(url, json=None, timeout=None):
        box["url"] = url
        box["json"] = json
        return _Resp()

    monkeypatch.setattr(ollama_client.httpx, "post", fake_post)
    return box


def test_generate_defaults_to_small_model(captured):
    ollama_client.generate("hi")
    assert captured["json"]["model"] == config.REASON_MODEL_SMALL
    # small tier now auto-unloads when idle (3976ff3): generate() defaults keep_alive to the small-tier
    # value so the ~4.6GB 7B sheds after a burst instead of staying resident on ollama's 5m default.
    assert captured["json"]["keep_alive"] == config.REASON_SMALL_KEEP_ALIVE


def test_generate_explicit_model_and_keep_alive(captured):
    ollama_client.generate("hi", model="custom:latest", keep_alive="30s")
    assert captured["json"]["model"] == "custom:latest"
    assert captured["json"]["keep_alive"] == "30s"


def test_reason_big_tier_uses_big_model_and_unloads(captured):
    ollama_client.reason("draft this", tier="big")
    assert captured["json"]["model"] == config.REASON_MODEL_BIG
    assert captured["json"]["keep_alive"] == config.REASON_BIG_KEEP_ALIVE
    assert captured["json"]["options"]["num_ctx"] == config.REASON_NUM_CTX_BIG


def test_reason_small_tier_uses_small_model(captured):
    ollama_client.reason("label this", tier="small")
    assert captured["json"]["model"] == config.REASON_MODEL_SMALL
    assert captured["json"]["options"]["num_ctx"] == config.REASON_NUM_CTX_SMALL


def test_generate_explicit_num_ctx(captured):
    ollama_client.generate("hi", num_ctx=512)
    assert captured["json"]["options"]["num_ctx"] == 512


def test_serialized_big_calls_are_mutually_exclusive(tmp_path, monkeypatch):
    """The cross-process model-load lock serializes heavy calls so two big models
    never co-load on 18GB. Two threads racing a slow serialized generate must not
    overlap inside the critical section."""
    import threading
    import time

    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(ollama_client, "available", lambda *a, **k: True)
    overlap = {"max": 0, "cur": 0}
    lock = threading.Lock()

    def fake_post(url, json=None, timeout=None):
        with lock:
            overlap["cur"] += 1
            overlap["max"] = max(overlap["max"], overlap["cur"])
        time.sleep(0.05)
        with lock:
            overlap["cur"] -= 1
        return _Resp()

    monkeypatch.setattr(ollama_client.httpx, "post", fake_post)
    threads = [threading.Thread(target=lambda: ollama_client.generate(
        "x", serialize=True)) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert overlap["max"] == 1                          # never two heavy calls at once


def test_reason_offline_returns_none(monkeypatch):
    monkeypatch.setattr(ollama_client, "available", lambda *a, **k: False)
    assert ollama_client.reason("x", tier="big") is None


def test_fit_truncates_long_text():
    assert ollama_client.fit("short", 100) == "short"
    out = ollama_client.fit("x" * 500, 50)
    assert len(out) <= 50 and out.endswith("…")


def test_ctx_char_budget_scales_with_window():
    small = ollama_client.ctx_char_budget(2048)
    big = ollama_client.ctx_char_budget(8192)
    assert big > small > 0
