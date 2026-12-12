"""The big-model RAM guard (folded from edge-llm-kit)."""

import pytest

from ambient import config
from ambient.llm import memory
from ambient.llm.memory import MemoryCeilingError


def test_guard_none_is_noop():
    memory.guard(None, "small tier")  # small/resident path → never blocks


def test_guard_passes_when_ample(monkeypatch):
    monkeypatch.setattr(memory, "available_ram_gb", lambda: 16.0)
    memory.guard(5.0, "big")  # 16 - 5 = 11 ≥ reserve → ok


def test_guard_aborts_when_would_breach_reserve(monkeypatch):
    monkeypatch.setattr(memory, "available_ram_gb", lambda: 5.0)
    with pytest.raises(MemoryCeilingError):
        memory.guard(3.0, "big")          # 5 - 3 = 2 < OS_RESERVE → abort


def test_guard_aborts_above_budget(monkeypatch):
    monkeypatch.setattr(memory, "available_ram_gb", lambda: 100.0)
    with pytest.raises(MemoryCeilingError):
        memory.guard(config.MODEL_BUDGET_GB + 1, "oversized")


def test_big_tier_degrades_under_pressure(store, monkeypatch):
    """A big-tier reason() returns None (not a crash) when RAM is tight — caller falls
    back to template/small. This is the whole point of the guard."""
    from ambient.llm import ollama_client
    monkeypatch.setattr(ollama_client, "available", lambda *a, **k: True)
    monkeypatch.setattr(memory, "available_ram_gb", lambda: 1.0)  # almost no free RAM
    # Should never reach httpx; if it did the test env has no Ollama anyway.
    assert ollama_client.reason("draft this", tier="big") is None


def test_available_ram_is_positive():
    assert memory.available_ram_gb() > 0
