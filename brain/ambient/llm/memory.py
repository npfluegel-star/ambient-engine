"""Live-RAM tripwire for big-model loads (folded in from edge-llm-kit).

Ambient already serializes big-model loads with a cross-process file lock + keep_alive,
but it never checks whether there's actually ENOUGH free RAM to load the big model right
now. On the 18GB machine — shared with the always-on twin, Ollama, and the user's apps — a
big-tier load under memory pressure thrashes. This module is the missing check: before a
big load, `guard()` reads live available RAM and raises `MemoryCeilingError` so the caller
degrades (to template/small) instead of swap-dying.

Fail-open by design (mirrors `_model_load_lock`'s `import fcntl` fallback): if psutil is
missing or unreadable, we assume a pessimistic floor and let the existing lock + keep_alive
do their job rather than blocking everything.
"""

from __future__ import annotations

from ambient import config


class MemoryCeilingError(RuntimeError):
    """Raised when loading a model would push the machine past its safe RAM ceiling."""


def available_ram_gb() -> float:
    """Currently-available RAM in GB (psutil); pessimistic fallback if psutil is absent
    so we err toward refusing a big load, never toward OOM."""
    try:
        import psutil

        return psutil.virtual_memory().available / (1024 ** 3)
    except Exception:  # noqa: BLE001 — psutil missing/unreadable → assume tight
        return config.OS_RESERVE_GB


def fits_budget(est_gb: float) -> bool:
    """True if a ~`est_gb` load stays within the model budget AND leaves the OS reserve."""
    if est_gb > config.MODEL_BUDGET_GB:
        return False
    return (available_ram_gb() - est_gb) >= config.OS_RESERVE_GB


def guard(est_gb: float | None, label: str) -> None:
    """Call before a heavy (big-tier / on-demand) model load. Raises MemoryCeilingError
    with actionable numbers if the load would breach the budget or the OS reserve floor.
    `est_gb=None` is a no-op (small/resident path)."""
    if est_gb is None:
        return
    avail = available_ram_gb()
    if est_gb > config.MODEL_BUDGET_GB:
        raise MemoryCeilingError(
            f"{label}: estimated {est_gb:.1f}GB exceeds the model budget "
            f"({config.MODEL_BUDGET_GB:.1f}GB).")
    if (avail - est_gb) < config.OS_RESERVE_GB:
        raise MemoryCeilingError(
            f"{label}: only {avail:.1f}GB free; loading ~{est_gb:.1f}GB would leave "
            f"<{config.OS_RESERVE_GB:.1f}GB reserve (twin + OS). Skipping big load.")
