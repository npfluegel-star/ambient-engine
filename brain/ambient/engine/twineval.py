"""Twin eval (Phase 4) — measure whether the distilled twin actually beats the baseline
on the user's tasks, so promotion is EARNED, not assumed. Runs a fixed task set through the
twin vs the big model, judges pairwise with the big model, stores a win-rate in `meta`.
`is_promoted()` gates whether the twin runs first in improve() and feeds catch relevance.

Read-only / proposal-only; no external writes.
"""

from __future__ import annotations

import json
import sqlite3

_META_KEY = "twin_eval"
PROMOTE_THRESHOLD = 0.55

# Fixed eval set — representative of what the twin is actually used for (rewrites/drafts).
EVAL_TASKS = [
    "Rewrite this Claude Code prompt to be sharper, keeping intent: fix the thing in the dashboard",
    "Rewrite to be sharper: make the tests pass",
    "Rewrite to be sharper: update the docs",
    "Draft a one-line follow-up to a founder after a strong first meeting",
    "Draft a terse internal note summarizing a deal call",
    "Draft a polite decline to a founder we're passing on",
    "Rewrite to be sharper: look into why the build is slow",
    "Draft a two-sentence intro connecting two founders",
    "Rewrite to be sharper: add caching",
    "Draft a quick check-in message to a portfolio company",
]


def _store(conn: sqlite3.Connection, payload: dict) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_META_KEY, json.dumps(payload)))
    conn.commit()


def get_eval(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (_META_KEY,)).fetchone()
    if not row:
        return {}
    try:
        return json.loads(row["value"]) or {}
    except (json.JSONDecodeError, TypeError):
        return {}


def is_promoted(conn: sqlite3.Connection, threshold: float = PROMOTE_THRESHOLD) -> bool:
    """True once the twin's measured win-rate vs the baseline clears the bar."""
    try:
        return float(get_eval(conn).get("win_rate", 0.0)) >= threshold
    except (TypeError, ValueError):
        return False


def _tally(verdicts: list[str]) -> dict:
    """Win-rate over DECISIVE comparisons (ties excluded from the denominator)."""
    wins = sum(1 for v in verdicts if v == "twin")
    losses = sum(1 for v in verdicts if v == "big")
    ties = len(verdicts) - wins - losses
    decisive = wins + losses
    return {"n": len(verdicts), "wins": wins, "losses": losses, "ties": ties,
            "win_rate": round(wins / decisive, 3) if decisive else 0.0}


def _judge(task: str, twin_out: str, big_out: str) -> str:
    """Pairwise judge via the big model. Returns 'twin' / 'big' / 'tie'."""
    from ambient.llm import ollama_client

    prompt = (f"Task: {task}\n\nOption A:\n{twin_out}\n\nOption B:\n{big_out}\n\n"
              "Which option is sharper and more in the user's natural voice? "
              "Answer with exactly one word: A, B, or tie.")
    out = (ollama_client.reason(prompt, tier="big", num_predict=4) or "").strip().lower()
    if out.startswith("a"):
        return "twin"
    if out.startswith("b"):
        return "big"
    return "tie"


def run(conn: sqlite3.Connection, tasks: list[str] | None = None) -> dict:
    """Run the eval, store + return the win-rate summary. Skips comparisons where either
    backend is down (fail-open)."""
    from ambient.engine.prompts import _TWIN_TEMPLATE
    from ambient.llm import ollama_client, twin_client

    verdicts: list[str] = []
    for t in (tasks or EVAL_TASKS):
        twin_out = twin_client.generate(_TWIN_TEMPLATE.format(task=t))
        big_out = ollama_client.reason(t, tier="big")
        if not (twin_out and twin_out.strip() and big_out and big_out.strip()):
            continue
        verdicts.append(_judge(t, twin_out.strip(), big_out.strip()))
    summary = _tally(verdicts)
    _store(conn, summary)
    return summary
