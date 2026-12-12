"""Thin Ollama client. Degrades gracefully when Ollama isn't running.

`available()` is cached so the rest of the system can cheaply branch on whether
embeddings / LLM summaries are possible. Every call returns None on failure
rather than raising — the catcher must never crash because a model is down.
"""

from __future__ import annotations

import contextlib
import sys

import httpx

from ambient import config
from ambient.llm import memory
from ambient.config import (
    EMBED_MODEL,
    OLLAMA_HOST,
    REASON_BIG_KEEP_ALIVE,
    REASON_MODEL,
    REASON_MODEL_BIG,
    REASON_MODEL_SMALL,
    REASON_NUM_CTX_BIG,
    REASON_NUM_CTX_SMALL,
    REASON_SMALL_KEEP_ALIVE,
)

_available: bool | None = None


def available(timeout: float = 0.5) -> bool:
    global _available
    if _available is not None:
        return _available
    try:
        r = httpx.get(f"{OLLAMA_HOST}/api/tags", timeout=timeout)
        _available = r.status_code == 200
    except (httpx.HTTPError, OSError):
        _available = False
    return _available


def reset_cache() -> None:
    global _available
    _available = None


def embed(text: str, timeout: float = 10.0) -> list[float] | None:
    if not available():
        return None
    try:
        r = httpx.post(
            f"{OLLAMA_HOST}/api/embeddings",
            json={"model": EMBED_MODEL, "prompt": text},
            timeout=timeout,
        )
        r.raise_for_status()
        return r.json().get("embedding")
    except (httpx.HTTPError, OSError, ValueError):
        return None


# Rough chars-per-token for Ollama (no tokenizer handle over HTTP). Used to turn a
# context-window budget into a char budget so spliced retrieval can't overflow num_ctx.
_CHARS_PER_TOKEN = 4


def fit(text: str, max_chars: int) -> str:
    """Truncate `text` to `max_chars` (marking the cut). The pragmatic OOM-safe way to
    bound unbounded retrieved/voice text before it's spliced into a small context window."""
    t = text or ""
    if len(t) <= max_chars:
        return t
    return t[: max(0, max_chars - 1)].rstrip() + "…"


def ctx_char_budget(num_ctx: int, reserve_tokens: int = 512, fraction: float = 0.6) -> int:
    """A conservative char budget for the spliced context portion of a prompt: a fraction
    of (num_ctx - generation/scaffold reserve), converted to chars."""
    usable = max(0, num_ctx - reserve_tokens)
    return int(usable * fraction * _CHARS_PER_TOKEN)


@contextlib.contextmanager
def _model_load_lock():
    """Cross-process advisory lock so a heavy (big/remote) model load never coincides
    with another model load — two big models co-resident would OOM/thrash on 18GB. The
    brain loop, remote-MCP, and the nightly precompute job are separate processes; this
    flock on a shared file under the data dir serializes them. Fail-open: any error
    (no fcntl, unwritable dir) just proceeds without the lock."""
    fh = None
    try:
        import fcntl

        from ambient.config import paths
        lock_path = paths().data_dir / "model_load.lock"
        fh = open(lock_path, "w")
        fcntl.flock(fh, fcntl.LOCK_EX)
    except Exception:  # noqa: BLE001 — lock is best-effort
        if fh is not None:
            fh.close()
        fh = None
    try:
        yield
    finally:
        if fh is not None:
            with contextlib.suppress(Exception):
                import fcntl
                fcntl.flock(fh, fcntl.LOCK_UN)
                fh.close()


def generate(prompt: str, timeout: float = 30.0, num_predict: int = 256,
             model: str | None = None, keep_alive: str | None = None,
             num_ctx: int | None = None, serialize: bool = False,
             est_gb: float | None = None, mem_label: str | None = None) -> str | None:
    """One reasoning call. `model` defaults to the small tier; `keep_alive` (e.g. "60s")
    unloads the model that soon after the call; `num_ctx` caps the context window (less
    KV-cache RAM); `serialize=True` holds the cross-process model-load lock so heavy
    loads don't co-reside on 18GB; `est_gb` (with `mem_label`) runs the live-RAM guard
    before the load and returns None (graceful) if there isn't safe headroom."""
    if not available():
        return None
    options: dict = {"num_predict": num_predict, "temperature": 0.2}
    if num_ctx is not None:
        options["num_ctx"] = num_ctx
    body: dict = {"model": model or REASON_MODEL, "prompt": prompt,
                  "stream": False, "options": options}
    # Default the small/frequent tier to REASON_SMALL_KEEP_ALIVE so it unloads when idle
    # (frees ~4.6GB on 18GB); the big tier passes its own keep_alive explicitly.
    body["keep_alive"] = keep_alive if keep_alive is not None else REASON_SMALL_KEEP_ALIVE
    cm = _model_load_lock() if serialize else contextlib.nullcontext()
    try:
        with cm:
            # Check headroom WHILE holding the load lock — any peer big load has finished
            # (and may be unloading), so this measures the true RAM available to us.
            memory.guard(est_gb, mem_label or (model or REASON_MODEL))
            r = httpx.post(f"{OLLAMA_HOST}/api/generate", json=body, timeout=timeout)
            r.raise_for_status()
            return (r.json().get("response") or "").strip()
    except memory.MemoryCeilingError as exc:
        print(f"skipping big-model load: {exc}", file=sys.stderr)  # graceful degrade
        return None
    except (httpx.HTTPError, OSError, ValueError):
        return None


def reason(prompt: str, tier: str = "small", timeout: float | None = None,
           num_predict: int = 256) -> str | None:
    """Tiered reasoning. tier="small" → fast frequent classification (resident, tight
    ctx); tier="big" → accurate generation on a larger model, loaded on-demand, unloaded
    after REASON_BIG_KEEP_ALIVE, and serialized so it never co-loads with another model.
    Accuracy over speed for the big tier."""
    if tier == "big":
        # Big model cold-loads (~tens of seconds to minutes on an M3 Pro), so give a
        # generous timeout, a roomier ctx, and the model-load lock; it unloads after.
        return generate(prompt, timeout=timeout or 300.0, num_predict=num_predict,
                        model=REASON_MODEL_BIG, keep_alive=REASON_BIG_KEEP_ALIVE,
                        num_ctx=REASON_NUM_CTX_BIG, serialize=True,
                        est_gb=config.EST_GB_BIG, mem_label=REASON_MODEL_BIG)
    return generate(prompt, timeout=timeout or 30.0, num_predict=num_predict,
                    model=REASON_MODEL_SMALL, num_ctx=REASON_NUM_CTX_SMALL)
