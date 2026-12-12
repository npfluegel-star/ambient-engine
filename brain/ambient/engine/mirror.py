"""The mirror (Prize B) — a grounded, pull-based self-portrait of how the user drives, centered on his
MECHANICAL inefficiencies so he compounds as an orchestrator.

Reframe (the user): the alpha is his JUDGMENT (near-optimal — don't touch it); the inefficiency is in his
MECHANICS. So the mirror surfaces: (1) where his actual driving falls short of styles he endorses
(style_gaps), (2) what he repeatedly corrects the AI on (recurring themes → candidates to ENCODE so
they stop recurring), (3) the higher-rung moves he under-executes (gap ∩ The Corner's frontier playbook
— the seed for the "optimized the user"). Deterministic, read-only. Never nudges him; he pulls it.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections import defaultdict
from typing import Any

_log = logging.getLogger(__name__)

_PLACEHOLDER = re.compile(r"\{[^}]*\}")  # Corner templates carry {evidence} — strip for static display

_GAP_THRESHOLD = 0.15   # only call a style "under-executed" if the endorsed-vs-actual gap clears this
_MIN_THEME = 2          # a correction theme must recur at least this many times to surface


def _recurring_themes(conn: sqlite3.Connection, limit: int = 8) -> list[dict[str, Any]]:
    """Themes the user repeatedly steers the AI on. SEMANTIC clusters of his judgment steers when ollama is
    up (real themes), else a frequent-significant-token fallback. Each high-count theme = 'the AI keeps
    needing this redirect' — a candidate to encode as a drive-like-me redline so it stops recurring."""
    # Semantic clusters first (real themes, not function-word frequency).
    try:
        from ambient.engine import semantic
        clusters = semantic.theme_clusters(conn)
        if clusters:
            return [{"theme": c["example"][:60], "count": c["count"], "examples": [c["example"]]}
                    for c in clusters[:limit]]
    except Exception:  # noqa: BLE001 — best-effort; fall back to token frequency
        pass

    from ambient.engine.drive_like_me import _tokens
    from ambient.store import judgments

    rows = judgments.list(conn, limit=1000)
    tok_rows: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        for t in _tokens(r.get("steer", "")):
            tok_rows[t].append((r.get("steer") or "")[:120])
    themes = [{"theme": t, "count": len(v), "examples": v[:3]}
              for t, v in tok_rows.items() if len(v) >= _MIN_THEME]
    themes.sort(key=lambda x: -x["count"])
    return themes[:limit]


def _under_used_frontier(gaps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Endorsed styles the user under-executes that map to a Corner frontier technique — the higher-rung
    move he under-uses. Grounded in the already-agreed playbook, not an invented optimum."""
    from ambient.corner.playbook import PLAYBOOK

    out = []
    for g in gaps:
        sig = g.get("signature", "")
        name = sig[len("style:"):] if sig.startswith("style:") else None
        tech = PLAYBOOK.get(name) if name else None
        if name and tech is None and (g.get("gap") or 0) >= _GAP_THRESHOLD:
            # A measured style over threshold with no playbook entry is a COVERAGE HOLE, not a
            # non-event: the ceiling can never nudge on it. This used to drop silently, which is
            # how a name mismatch (`dont-thrash` vs `stop-flogging-a-stuck-model`) killed the
            # ceiling entirely and went unnoticed for its last 97 calls.
            _log.warning("ceiling: no playbook entry for style %r (gap %.3f) — cannot nudge",
                         name, g.get("gap") or 0)
        if tech and (g.get("gap") or 0) >= _GAP_THRESHOLD:
            move = _PLACEHOLDER.sub("this change", tech.live_reveal or tech.reveal)  # no {evidence} leak
            out.append({"technique": name, "rung": tech.rung, "gap": g["gap"],
                        "recent_consistency": g.get("recent_consistency"),
                        "frontier_move": move[:200]})
    return out


def _top_leverage(gaps, recurring, under_used) -> list[dict[str, Any]]:
    """The 1-3 highest-leverage things to focus on, human-readable."""
    out = []
    if gaps and gaps[0].get("gap"):
        g = gaps[0]
        pct = int((g.get("recent_consistency") or 0) * 100)
        out.append({"kind": "gap", "leverage": g["gap"],
                    "what": f"You endorse {g['signature']} but do it {pct}% of the time — your biggest gap."})
    if under_used:
        u = under_used[0]
        out.append({"kind": "frontier", "leverage": u["gap"],
                    "what": f"Under-executed frontier move: {u['technique']} (rung {u['rung']}). {u['frontier_move']}"})
    if recurring:
        t = recurring[0]
        out.append({"kind": "recurring", "leverage": t["count"],
                    "what": f"You steer the AI on '{t['theme']}' {t['count']}× — consider encoding it as a redline so it stops recurring."})
    return out


def mirror(conn: sqlite3.Connection, sessions: list | None = None) -> dict[str, Any]:
    """The user's grounded self-portrait: style gaps, recurring-correction themes, under-used frontier
    moves, and the top-leverage focus. Read-only; `sessions` injectable for tests."""
    from ambient.drive import gap

    gaps = gap.style_gaps(conn, sessions=sessions)
    recurring = _recurring_themes(conn)
    under_used = _under_used_frontier(gaps)
    return {"gaps": gaps, "recurring": recurring, "under_used": under_used,
            "top_leverage": _top_leverage(gaps, recurring, under_used)}
