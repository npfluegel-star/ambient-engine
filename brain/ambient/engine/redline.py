"""The redline-gate grounding — the user's specific "what I push back on" patterns, for the live self-check.

MEASURED, LIVE (`uv run ambient redline-eval`, reproduced 2026-07-29): episodes=1769, gate_fired=22,
interventions=492, tp=6, fp=16, fn=486 → **precision 0.273, recall 0.012**. That is the only number in
this repo that can be reproduced on demand. It says the live gate surfaced a warning before 6 of 492
real interventions.

A prior claim of "~0.43 recall / 0.47 precision (held-out n=150, 3x a generic engineer)" is UNREPRODUCIBLE
and has been retired from this docstring. It traces to commit e61057a, whose diff contains no eval
harness, no dataset and no held-out split; nothing in the repo can regenerate it.

The two numbers do measure different things, and that is a real caveat — per e61057a's commit message the
0.43/0.47 was an offline test scored by an INDEPENDENT judge, whereas 0.012/0.273 is the live SELF-check,
where `flagged` is set only when the session itself chose to surface a `⚠`. But the caveat does not rescue
the number: precision (0.273) is the metric least sensitive to the low fire rate, and it is well under the
advertised 0.47. Treat the gate as unproven, not as validated. (kNN over situation-embeddings got 0.014
recall — separately measured, also dead; see `drive/backtest.py`.)

This module builds the compact grounding the live gate injects (MCP `redline_context` + the Stop hook
`deploy/redline-gate-hook.py`): the deduped principles behind his real interventions + a few vivid
examples in his own words. Read-only; drawn from drive_episodes (the Claude-extracted corpus).
"""

from __future__ import annotations

import sqlite3
from typing import Any

INTERVENE = ("redline", "rebuild", "pivot", "correct")
_KIND_ORDER = {"redline": 0, "rebuild": 1, "pivot": 2, "correct": 3}


def digest(conn: sqlite3.Connection, max_principles: int = 24, max_examples: int = 6) -> dict[str, Any]:
    """The user's redline grounding: deduped principles (redline/rebuild first) + a few example interventions
    in his own words. Empty-safe (returns empty lists if the corpus has no interventions yet)."""
    from ambient.store import episodes
    rows = [r for r in episodes.all_episodes(conn) if r.get("action_class") in INTERVENE]
    rows.sort(key=lambda r: _KIND_ORDER.get(r.get("action_class"), 9))

    seen: set[str] = set()
    principles: list[str] = []
    for r in rows:
        p = (r.get("principle") or "").strip()
        key = " ".join(p.split()).lower()[:60]
        if p and key not in seen:
            seen.add(key)
            principles.append(f"- [{r['action_class']}] {p}")
        if len(principles) >= max_principles:
            break

    examples: list[str] = []
    for r in rows:
        if r.get("action_class") in ("redline", "rebuild"):
            na = " ".join((r.get("user_action") or "").split())
            if na:
                examples.append(f'- "{na[:160]}"')
        if len(examples) >= max_examples:
            break
    return {"n_intervene": len(rows), "principles": principles, "examples": examples}


def gate_eval(conn: sqlite3.Connection) -> dict[str, Any]:
    """Live self-measurement of the gate (Stage 2b), PURELY from transcripts: each episode records
    whether the prior turn FIRED the gate (`flagged`) and what the user actually did next (`action_class`).
    So precision = of the turns the gate flagged, how often the user actually intervened; recall = of his
    interventions, how many the gate caught. No fragile logging — the ⚠ marker + his next move are both
    in the transcript. Accrues as the gate runs live; this is the signal that lets us tune it."""
    from ambient.store import episodes
    rows = episodes.all_episodes(conn)
    n = len(rows)
    flagged = [r for r in rows if r.get("flagged")]
    intervened = [r for r in rows if r.get("action_class") in INTERVENE]
    tp = sum(1 for r in flagged if r.get("action_class") in INTERVENE)
    fp = len(flagged) - tp
    fn = len(intervened) - tp
    prec = tp / (tp + fp) if (tp + fp) else None
    rec = tp / (tp + fn) if (tp + fn) else None
    return {"episodes": n, "gate_fired": len(flagged), "interventions": len(intervened),
            "tp": tp, "fp": fp, "fn": fn,
            "precision": round(prec, 3) if prec is not None else None,
            "recall": round(rec, 3) if rec is not None else None,
            "note": "accrues as the gate runs live; 0 fired = gate not exercised yet"}


def digest_text(conn: sqlite3.Connection) -> str:
    """The injectable grounding block. Empty string if there are no interventions to ground on."""
    d = digest(conn)
    if not d["principles"]:
        return ""
    lines = ["the user's redline patterns — what he pushes back on (grounded in his real interventions):"]
    lines += d["principles"]
    if d["examples"]:
        lines.append("A few in his own words:")
        lines += d["examples"]
    return "\n".join(lines)
