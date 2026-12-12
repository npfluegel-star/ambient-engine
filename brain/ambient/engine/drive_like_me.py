"""Drive-like-me (Prize A) — make the AI drive like the user, hands-off.

Two deterministic, read-only helpers the interactive session consumes:
  - preamble(conn): the up-front "how the user drives" injection = his accepted style principles +
    the distilled patterns of what he redlines/rebuilds/corrects + the SELF-CHECK protocol.
  - relevant(conn, context): before declaring done, the session retrieves past judgment moments
    relevant to its work, so it can self-critique ("am I about to repeat something the user corrected?").

Model-free. Consumes the judgment corpus + accepted styles READ-ONLY — never writes. The only model
work (the self-critique) is done by the interactive session itself; nothing here calls a model.
"""

from __future__ import annotations

import sqlite3
from typing import Any

# The behavioral contract injected up front + reinforced by the Stop-hook. Matches the user's chosen
# gate behavior: silent-correct HIGH-confidence redline matches, surface MEDIUM, never hard-block,
# never interrupt him mid-flow — act only on your own output at "done".
SELF_CHECK = (
    "Before you declare this done, self-check against how the user drives: call the `check_judgment` "
    "MCP tool with a one-line summary of your work/plan. The result has two lists — `matches` (past "
    "redlines/corrections whose text OVERLAPS your current work; these are the relevant ones, ranked "
    "by a `score`) and `recent` (background patterns with NO overlap to this work). ONLY act on "
    "`matches`: if a match is STRONG/specific (you're about to repeat that exact thing), fix it "
    "silently and note it in one line; if it's a weaker match, surface it ('you've redlined X before "
    "— want me to change it?') and let him decide. NEVER silently fix based on a `recent` item — it "
    "has no overlap with this work; at most mention one. If there are no matches, just proceed. "
    "Never hard-block, never interrupt him mid-flow — this acts on YOUR output at done."
)

_STOP = frozenset(
    # articles/preps/pronouns/conjunctions + conversational filler + generic verbs — so themes are
    # DOMAIN words (util, test, simpler, existing…), not function words (wait, then, but, have…).
    "a an and the to of in on for with is are be it this that these those i you we my your his her "
    "our their they them we us no not do does did done doing can could would should will might may "
    "just like how what when where why into out from as at or if but there here have has had was were "
    "been being am so too then than about over under off up down all both each few many such same own "
    "wait want need make made get got go went going come came look looking see saw know knew say said "
    "tell told think thought really actually maybe kind sort thing things stuff something anything "
    "okay ok yeah yes nope lets let now back again still even only very much more most some any one two "
    "good great fine nice sure well right also because while its it's don't dont you're your we're "
    # contraction stems left by tokenizing "don't"/"isn't"/… + a few remaining generics
    "don isn aren wasn doesn didn couldn wouldn shouldn won hasn haven weren wont cant way ways "
    "before after around every everything anything nothing someone anyone another whatever able".split())
_MAX_STEER = 160


def _tokens(text: str) -> set[str]:
    out = set()
    tok: list[str] = []
    for ch in (text or "").lower():
        if ch.isalnum():
            tok.append(ch)
        elif tok:
            w = "".join(tok)
            if len(w) >= 3 and w not in _STOP:
                out.add(w)
            tok = []
    if tok:
        w = "".join(tok)
        if len(w) >= 3 and w not in _STOP:
            out.add(w)
    return out


def _fmt(j: dict[str, Any]) -> dict[str, Any]:
    return {"kind": j.get("kind"), "steer": (j.get("steer") or "")[:_MAX_STEER],
            "change": j.get("change"), "session_id": j.get("session_id")}


_KIND_ORDER = {"rebuild": 0, "taste": 1, "structure": 2, "correction": 3}
_SEM_THRESHOLD = 0.5   # a semantic match must clear this cosine, else it's not a real match (C5 fix)


def _keyword_matches(context: str, rows: list, limit: int) -> list[dict[str, Any]]:
    ctx = _tokens(context)
    scored = []
    for r in rows:
        s = len(ctx & _tokens(f"{r.get('steer', '')} {r.get('context', '')} {r.get('change', '')}"))
        if s > 0:
            scored.append((s, r))
    scored.sort(key=lambda sr: -sr[0])
    return [dict(_fmt(r), score=s) for s, r in scored[:limit]]


def relevant(conn: sqlite3.Connection, context: str, limit: int = 8) -> dict[str, Any]:
    """Judgment moments for the session to self-critique against. Returns TWO clearly-separated lists
    so the session never mistakes background for relevance (and never silently 'fixes' a non-match):
      - matches: past judgments genuinely relevant to `context`, ranked — SEMANTIC (nomic embeddings,
        cosine ≥ threshold) when ollama is up, else deterministic keyword overlap.
      - recent:  high-signal recent judgments (NO relevance) — BACKGROUND only, never act on them.
    Read-only."""
    from ambient.store import judgments

    rows = judgments.list(conn, limit=500)
    if not rows:
        return {"matches": [], "recent": []}
    recent = sorted(rows, key=lambda r: _KIND_ORDER.get(r.get("kind"), 9))[:min(limit, 5)]
    # Semantic first (thresholded so weak similarity isn't presented as a match); keyword fallback.
    matches: list[dict[str, Any]] = []
    try:
        from ambient.engine import semantic
        sem = [r for r in semantic.similar_judgments(conn, context, limit)
               if (r.get("_score") or 0) >= _SEM_THRESHOLD]
        matches = [dict(_fmt(r), score=r.get("_score")) for r in sem]
    except Exception:  # noqa: BLE001 — semantic is best-effort; fall back to keyword
        matches = []
    if not matches:
        matches = _keyword_matches(context, rows, limit)
    return {"matches": matches, "recent": [_fmt(r) for r in recent]}


FRONTIER = (
    "Frontier upgrades — the optimized-the user move: the user's JUDGMENT (what to build, when to rebuild, "
    "his taste) is the alpha — apply it exactly. But where a move below is one he ENDORSES yet "
    "UNDER-EXECUTES, do the FRONTIER version at scale, not his habit — e.g. fan out to many parallel "
    "subagents on a wide change, not 4-5. His judgment already endorsed the move; only his mechanics "
    "lag, and that's the part to exceed. NEVER 'optimize' his judgment, taste, or rebuild-timing — "
    "those aren't the inefficiency; only scale the mechanics."
)


MIN_APPLICABLE_FRONTIER = 4   # don't fire a "frontier upgrade" off one or two sessions (ground it)


def frontier(conn: sqlite3.Connection, sessions: list | None = None,
             gap_threshold: float = 0.15) -> list[dict[str, Any]]:
    """Endorsed moves the user UNDER-EXECUTES that map to a Corner frontier technique — where the AI
    should do the frontier version (at scale), not the user's habit. Grounded in the already-agreed
    playbook + measured style_gaps; NEVER an invented optimum, and only executional moves (mechanics),
    never judgment. Read-only; fully guarded (any failure → [] so it never crashes the preamble).
    Returns only the technique + measured gap — the general 'go to the frontier version' framing lives
    in the FRONTIER constant, NOT the Corner's present-tense LIVE templates (those are for mid-session
    injection after a detected behavior + carry a {evidence} placeholder — wrong for a static preamble).
    `sessions` injectable for tests. (Spec 4 — the optimized the user.)"""
    try:
        from ambient.corner.playbook import PLAYBOOK
        from ambient.drive import gap

        out = []
        for g in gap.style_gaps(conn, sessions=sessions):
            sig = g.get("signature", "")
            name = sig[len("style:"):] if sig.startswith("style:") else None
            tech = PLAYBOOK.get(name) if name else None
            if (tech and (g.get("gap") or 0) >= gap_threshold
                    and (g.get("applicable_n") or 0) >= MIN_APPLICABLE_FRONTIER):
                out.append({"technique": name, "rung": tech.rung, "gap": g["gap"],
                            "recent_consistency": g.get("recent_consistency"),
                            "applicable_n": g.get("applicable_n")})
        return out
    except Exception:  # noqa: BLE001 — read-only, best-effort; MUST never crash the preamble
        return []


def preamble(conn: sqlite3.Connection, sessions: list | None = None, max_patterns: int = 8) -> str:
    """The up-front 'how the user drives' injection = accepted styles + what he redlines + the
    self-check protocol. Compact + token-aware. Read-only; empty-safe."""
    from ambient.engine import twin
    from ambient.store import judgments

    parts: list[str] = []
    # Each section is independently guarded (broad, not just sqlite3.Error) so a failure in one
    # never drops the others — and SELF_CHECK ALWAYS survives (it's appended unconditionally below).
    try:
        sb = twin.style_preamble(conn)
        if sb:
            parts.append(sb)
    except Exception:  # noqa: BLE001
        pass

    # Distilled 'what the user redlines' — his richest judgment signals, recent-first.
    try:
        js = judgments.list(conn, limit=200)
        if js:
            order = {"rebuild": 0, "taste": 1, "structure": 2, "correction": 3}
            js.sort(key=lambda r: (order.get(r.get("kind"), 9)))
            lines = ["What the user redlines / how he steers (avoid repeating these):"]
            for j in js[:max_patterns]:
                lines.append(f"- [{j.get('kind')}] {(j.get('steer') or '')[:_MAX_STEER]}")
            parts.append("\n".join(lines))
    except Exception:  # noqa: BLE001
        pass

    # Frontier upgrades (the optimized-the user move): endorsed-but-under-executed MECHANICS → go bigger.
    # frontier() is itself fully guarded. The per-line text is a clean general directive (no live
    # template, no {evidence} leak); the concrete framing lives in the FRONTIER constant.
    fr = frontier(conn, sessions=sessions)
    if fr:
        lines = [FRONTIER]
        for f in fr:
            pct = int((f.get("recent_consistency") or 0) * 100)
            lines.append(
                f"- {f['technique']} (rung {f.get('rung')}; you do it ~{pct}% of the sessions you "
                f"endorse it) — go to the frontier version, don't default to your habitual scale.")
        parts.append("\n".join(lines))

    parts.append(SELF_CHECK)  # ALWAYS — the protocol must survive any section failing
    return "\n\n".join(p for p in parts if p)
