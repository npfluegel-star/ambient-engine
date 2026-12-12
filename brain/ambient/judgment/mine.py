"""Deterministic, model-free mining of judgment CANDIDATES from transcript history.

Backfills the corpus so the reviewable asset isn't empty on day one, and catches moments the
in-moment capture missed. Every mined row is a CANDIDATE (provenance='mined', confidence<1.0) —
lower-trust than an in-moment capture, and deduped against in-moment rows so it can't double a
moment the session already understood.

Signal: the user's steering shows up in his PROMPTS. We classify each non-opening user prompt by a
priority lexicon — rebuild (rarest/richest) > taste > correction. Structure judgments are left to
in-moment capture (not reliably minable). No model; the interactive session does the understanding.

Usage: python -m ambient.judgment.mine [--once] [--dry-run] [--projects DIR]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

from ambient.corner.backtest import iter_sessions
from ambient.corner.parse import parse_session

# System/tool/hook content that leaks into the transcript as "user" text but is NOT the user typing.
# Dropped before classification (high-precision signals — unlikely in a real steering prompt).
_INJECTED = re.compile(
    r"(^\s*<)|(\btool-use-id\b)|(\btask-id\b)|(<task-notification)|(Base directory for this skill)|"
    r"(<system-reminder)|(UserPromptSubmit hook)|(This session is being continued)|"
    r"(^\s*You have (?:the \*\*|access to))|(plugins/cache/claude-plugins)|(^\s*Caveat:)", re.I)

# Priority-ordered lexicons. rebuild is most specific → checked first.
_REBUILD = re.compile(
    r"\b(rebuild|re-?architect|restructure|start over|from scratch|scrap (?:it|this|that)|"
    r"redo (?:it|this|from)|redesign|ground[- ]?up|tear (?:it|this) down|rewrite the whole|"
    r"steps? back)\b", re.I)
_TASTE = re.compile(
    r"\b(ai slop|slop|too generic|looks? (?:ai|generic|templated?|tacky)|not clean|cleaner|"
    r"ugly|template-?y|feels? generic)\b", re.I)
# Corrections lead with a redirect (higher precision than 'contains "no" anywhere').
_CORRECTION_OPENER = re.compile(
    r"^\s*(no[,. ]|nope|actually|instead|wait[,. ]|don'?t\b|stop\b|revert|undo\b|"
    r"that'?s not|not quite|hold on|scratch that|rather than)", re.I)
_CORRECTION_PHRASE = re.compile(
    r"\b(that'?s not what|not what i|you missed|revert|undo that|go the other way)\b", re.I)

MIN_LEN = 3   # words — ignore trivial prompts ("ok", "yes")
MAX_STEER = 240


def classify(prompt: str) -> str | None:
    """rebuild | taste | correction | None for one user prompt."""
    p = (prompt or "").strip()
    if len(p.split()) < MIN_LEN or _INJECTED.search(p):
        return None
    if _REBUILD.search(p):
        return "rebuild"
    if _TASTE.search(p):
        return "taste"
    if _CORRECTION_OPENER.match(p) or _CORRECTION_PHRASE.search(p):
        return "correction"
    return None


_CONF = {"rebuild": 0.6, "taste": 0.5, "correction": 0.45}


def mine(projects: Path | None = None, min_lines: int = 20) -> list[dict[str, Any]]:
    """Return mined judgment candidates (not yet inserted). Deterministic, model-free."""
    projects = projects or (Path.home() / ".claude" / "projects")
    out: list[dict[str, Any]] = []
    if not projects.exists():
        return out
    for path in iter_sessions(projects, min_lines):
        s = parse_session(path)
        if s.is_sidechain:
            continue
        project = Path(s.cwd).name if s.cwd else None
        # skip the first prompt — a correction/rebuild is a redirect of something already underway
        for prompt in s.user_prompts[1:]:
            kind = classify(prompt)
            if not kind:
                continue
            out.append({
                "session_id": s.session_id, "project": project, "kind": kind,
                "context": "(mined from transcript — before/after not reconstructed)",
                "steer": " ".join(prompt.split())[:MAX_STEER],
                "change": None, "provenance": "mined", "confidence": _CONF[kind],
            })
    return out


def propose(conn, projects: Path | None = None, min_lines: int = 20) -> int:
    """Mine + insert candidates. Skips any whose content signature already exists (repeat runs +
    anything already captured in-moment) — WITHOUT the coarse dedup that could drop distinct rows."""
    from ambient.store import judgments
    judgments.ensure(conn)
    seen = judgments.known_content_sigs(conn)
    n = 0
    for cand in mine(projects, min_lines):
        sig = judgments.content_sig(cand["session_id"], cand["kind"], cand["steer"])
        if sig in seen:
            continue
        if judgments.insert(conn, {**cand, "dedup_key": sig}):
            n += 1
            seen.add(sig)
    conn.commit()
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Mine judgment candidates from transcripts (model-free).")
    ap.add_argument("--once", action="store_true", help="mine + insert into the store")
    ap.add_argument("--dry-run", action="store_true", help="print candidates, write nothing")
    ap.add_argument("--projects", default=None)
    ap.add_argument("--min-lines", type=int, default=20)
    args = ap.parse_args(argv)
    projects = Path(args.projects) if args.projects else None

    cands = mine(projects, args.min_lines)
    from collections import Counter
    by = Counter(c["kind"] for c in cands)
    print(f"=== {len(cands)} judgment candidate(s): {dict(by)} ===")
    for c in cands[:40]:
        print(f"  [{c['kind']:11}] {c['steer'][:90]}")
    write = args.once and not args.dry_run
    if not write:
        print("\n(dry-run — nothing written; pass --once to enqueue)")
        return 0
    from ambient.store import db
    db.init()
    conn = db.connect()
    try:
        n = propose(conn, projects, args.min_lines)
        print(f"\ninserted {n} new candidate(s) (dedup dropped {len(cands) - n})")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
