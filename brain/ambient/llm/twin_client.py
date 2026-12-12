"""Thin client for the local "user-twin" LoRA, served by mlx_lm.server (OpenAI-
compatible). Mirrors ollama_client: available() is cached, every call returns None
on failure rather than raising — the brain must never crash because the twin is down.
"""

from __future__ import annotations

import httpx

from ambient.config import TWIN_HOST, TWIN_MODEL

_available: bool | None = None


def available(timeout: float = 0.5) -> bool:
    global _available
    if _available is not None:
        return _available
    try:
        r = httpx.get(f"{TWIN_HOST}/v1/models", timeout=timeout)
        _available = r.status_code == 200
    except (httpx.HTTPError, OSError):
        _available = False
    return _available


def reset_cache() -> None:
    global _available
    _available = None


def generate(prompt: str, timeout: float = 30.0, max_tokens: int = 200,
             temperature: float = 0.3) -> str | None:
    if not available():
        return None
    try:
        r = httpx.post(
            f"{TWIN_HOST}/v1/completions",
            json={"model": TWIN_MODEL, "prompt": prompt, "max_tokens": max_tokens,
                  "temperature": temperature, "stream": False},
            timeout=timeout,
        )
        r.raise_for_status()
        return (r.json()["choices"][0].get("text") or "").strip()
    except (httpx.HTTPError, OSError, ValueError, KeyError, IndexError):
        return None


def chat(messages: list[dict], timeout: float = 30.0, max_tokens: int = 200,
         temperature: float = 0.2) -> str | None:
    """Chat-style call (system + user messages) — better instruction-following than
    raw completion, so rewrites come out clean. None on any failure."""
    if not available():
        return None
    try:
        r = httpx.post(
            f"{TWIN_HOST}/v1/chat/completions",
            json={"model": TWIN_MODEL, "messages": messages, "max_tokens": max_tokens,
                  "temperature": temperature, "stream": False},
            timeout=timeout,
        )
        r.raise_for_status()
        return (r.json()["choices"][0]["message"].get("content") or "").strip()
    except (httpx.HTTPError, OSError, ValueError, KeyError, IndexError):
        return None


def predict_relevance(trigger: str, headline: str | None,
                      rationale: str | None) -> float | None:
    """How likely is the user to act on this catch? 1.0 (useful) / 0.0 (not), or None
    if the twin is unavailable. Uses the same prompt the twin was trained on
    (train/prepare.py's catch task), so the model answers in-distribution."""
    prompt = (
        "Was this proactive nudge useful to the user? Answer 'useful' or 'not useful'.\n"
        f"Nudge ({trigger}): {headline or ''}. {rationale or ''}\n"
        "Answer:")
    out = generate(prompt, max_tokens=4, temperature=0.0)
    if out is None:
        return None
    return 1.0 if "useful" in out.lower() and "not useful" not in out.lower() else 0.0
