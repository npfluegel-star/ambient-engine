"""Revealed-preference labeler (F1 keystone) — mine the user's ENDORSEMENT from behavior, not gold.

The style reward model (drive/reward.py) is dormant on ~4 hand-grades. But the user's ACTIONS are a
massive endorsement signal we throw away: when he corrects/retries a prompt, or redlines a moment
with a judgment, he is REJECTING an approach; when a prompt lands clean and he moves on, he is
tacitly ENDORSING it. This module applies the drive/outcome.py auto-labeling trick to the
ENDORSEMENT target — turning behavioral traces into weighted (approach-text, accept/reject) rows.

Deterministic + model-free + stdlib-only (mirrors drive/labels.py). Emits rows the endorsement
reward (drive/endorse.py) trains on. Provenance is always 'revealed', weight < gold (1.0): revealed
preference is real but noisier than a grade ("didn't redline" is weaker than "graded accept").

Honest scope: this NEVER produces gold and NEVER promotes anything — grade_style stays the sole
certification. Revealed rows corroborate; the user's verdict certifies (mirrors reward.py's invariant).
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ambient.engine import prompts as _prompts
from ambient.store import judgments as _judgments

PROVENANCE = "revealed"

# Weights — all below gold's 1.0 and ordered by signal strength.
CORRECTED_REJECT_W = 0.7   # next prompt was a correction/retry: a clear revealed rejection
CLEAN_ENDORSE_W = 0.5      # prompt landed clean and he moved on: tacit endorsement
CONTEXT_REJECT_W = 0.4     # the redlined prior situation described in a judgment's context
# A judgment's `steer` IS the endorsed corrective direction. Weight by kind (rarer = richer),
# mirroring the mining confidences in judgment/mine.py.
STEER_ENDORSE_W = {"rebuild": 0.6, "taste": 0.5, "structure": 0.5, "correction": 0.45}

_MIN_TEXT = 12             # ignore trivially-short texts (no approach content to learn from)


def _clean(text: str | None) -> str:
    return " ".join((text or "").split())


def _prompt_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Revealed accept/reject from code_prompts: `corrected` = rejected, clean-land = endorsed."""
    out: list[dict[str, Any]] = []
    rows = conn.execute(
        "SELECT text, edits_after, commands_after, errors_after, corrected "
        "FROM code_prompts WHERE text IS NOT NULL AND length(text) > 8").fetchall()
    for r in rows:
        p = dict(r)
        text = _clean(p["text"])
        if len(text) < _MIN_TEXT:
            continue
        if p["corrected"]:                       # he corrected/retried → rejected the approach
            out.append({"text": text, "label": 0, "weight": CORRECTED_REJECT_W,
                        "provenance": PROVENANCE, "source": "prompt_corrected"})
        elif _prompts._effective(p):             # landed clean, no correction → tacit endorse
            out.append({"text": text, "label": 1, "weight": CLEAN_ENDORSE_W,
                        "provenance": PROVENANCE, "source": "prompt_clean"})
        # else: ambiguous (no edits but not corrected, or errors without a retry) → abstain
    return out


def _judgment_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Revealed accept/reject from judgments: `steer` = endorsed direction; a correction/rebuild's
    `context` = the redlined prior approach."""
    out: list[dict[str, Any]] = []
    for j in _judgments.list(conn, kind=None, limit=5000):
        kind = j.get("kind")
        steer = _clean(j.get("steer"))
        # confidence scales the kind weight: an in_moment redline (1.0) counts more than a mined one.
        conf = float(j.get("confidence") or 0.5)
        if kind in STEER_ENDORSE_W and len(steer) >= _MIN_TEXT:
            out.append({"text": steer, "label": 1,
                        "weight": round(STEER_ENDORSE_W[kind] * conf, 3),
                        "provenance": PROVENANCE, "source": f"judgment_steer:{kind}"})
        # The situation a correction/rebuild redlined is a rejected approach (taste/structure name a
        # preference, not necessarily a rejected prior — so only the corrective kinds contribute here).
        ctx = _clean(j.get("context"))
        if kind in ("correction", "rebuild") and len(ctx) >= _MIN_TEXT:
            out.append({"text": ctx, "label": 0, "weight": round(CONTEXT_REJECT_W * conf, 3),
                        "provenance": PROVENANCE, "source": f"judgment_context:{kind}"})
    return out


def revealed_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """All revealed-preference training rows: {text, label, weight, provenance, source}."""
    _judgments.ensure(conn)
    return _prompt_rows(conn) + _judgment_rows(conn)


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = revealed_rows(conn)
    by_source: dict[str, int] = {}
    pos = 0
    for r in rows:
        by_source[r["source"]] = by_source.get(r["source"], 0) + 1
        pos += r["label"]
    return {"total": len(rows), "endorse": pos, "reject": len(rows) - pos,
            "by_source": by_source}
