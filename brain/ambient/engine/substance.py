"""Substantiveness sensor (The Flower, F2) — how the bloom decides to open, and how wide.

The flower must APPEAR, not be invoked. This sizes an incoming intent so the bloom is a dimmer, not a switch:
  none → "move that file", "what's in config.py"  (no swarm; don't touch it)
  bud  → a small real change (1 builder + 1 critic)
  full → something substantive (the whole swarm: builders + scouts + critics + speculators)

DEFAULT-DENY on size: anything it can't confidently read as substantive gets the SMALLER bloom. A false 'none' just
means the user works normally (cheap); a false 'full' spends real tokens with no human veto (the user chose fully-auto), so
the sensor is deliberately conservative and the budget ceiling is the backstop.

Model-free + fast (it runs in a UserPromptSubmit hook on EVERY prompt — it must never be slow or flaky). Heuristic by
design, and honest about it: it grounds in signals the system already measures where they're available (novelty via
retrieval sparsity, a known friction/ceiling match) and otherwise reads the shape of the ask.
"""

from __future__ import annotations

import re
import sqlite3

NONE, BUD, FULL = "none", "bud", "full"

# TRIVIAL: file-shuffling / lookups / one-liners. A bloom here would be pure waste → never swarm.
_TRIVIAL = re.compile(
    r"^\s*(move|rename|copy|delete|remove|open|show|list|read|cat|ls|find|grep|where is|what is|what's|print|echo|"
    r"tell me|explain|look at|check|is there|does|did|how many|when did)\b", re.I)

# BUILD verbs — the ask is to CHANGE a system, not look at it.
_BUILD = re.compile(
    r"\b(build|implement|refactor|design|harden|wire|architect|add|fix|write|create|migrat|integrat|rework|"
    r"redesign|extend|optimi[sz]e|instrument|automate|port|replace|rewrite|scaffold|ship)\b", re.I)

# SYSTEM nouns — a build verb aimed at a real system (not a file) is substantive.
_SYSTEM = re.compile(
    r"\b(engine|store|module|service|pipeline|api|schema|hook|gate|loop|agent|orchestrat|verifier|classifier|"
    r"parser|index|cache|queue|daemon|server|endpoint|migration|test suite|eval|harness|feature|system|"
    r"architecture|flow|layer|driver|petal|flower)\b", re.I)

# MULTI-STEP markers — the ask contains more than one move (a DAG, not a step).
_MULTI = re.compile(r"\b(and then|then|also|plus|as well as|after that|followed by|,\s*and)\b", re.I)

# EXPLICIT scale — the user naming size directly.
_BIG = re.compile(r"\b(end.to.end|whole|entire|across|everywhere|all the|full|from scratch|overhaul|rebuild)\b", re.I)

_MIN_SUBSTANTIVE_WORDS = 6      # below this an ask is almost never a real build
_FULL_SCORE = 3                 # score needed for the full swarm (deliberately conservative)


def _score(text: str) -> tuple[int, list[str]]:
    """Additive evidence that this is substantive. Returns (score, why)."""
    s, why = 0, []
    if _BUILD.search(text):
        s += 1; why.append("build-verb")
    if _SYSTEM.search(text):
        s += 1; why.append("names-a-system")
    if _MULTI.search(text):
        s += 1; why.append("multi-step")
    if _BIG.search(text):
        s += 1; why.append("explicit-scale")
    if len(text.split()) >= 25:
        s += 1; why.append("long-ask")
    return s, why


def size(text: str, conn: sqlite3.Connection | None = None) -> dict:
    """Size the bloom for an incoming intent → {size, why, score}. DEFAULT-DENY: unreadable/garbage/short/trivial
    input → 'none'. A build-shaped ask at a system → at least 'bud'; enough evidence → 'full'."""
    t = str(text or "").strip()
    if not t or len(t.split()) < 3:
        return {"size": NONE, "why": ["too-short"], "score": 0}
    if _TRIVIAL.match(t) and not _BUILD.search(t):
        return {"size": NONE, "why": ["trivial-ask"], "score": 0}
    if not _BUILD.search(t):
        return {"size": NONE, "why": ["no-build-verb"], "score": 0}   # a question/lookup, not a change
    if len(t.split()) < _MIN_SUBSTANTIVE_WORDS:
        return {"size": BUD, "why": ["build-verb", "short"], "score": 1}

    s, why = _score(t)

    # PURE TEXT, DETERMINISTIC. An earlier version added a DB-grounded "novel-shape" bump (retrieval sparsity). It was
    # REMOVED: on the user's 40-item labeled real-ask set it changed NOTHING (text-only matched his line 40/40), and a
    # sensor that runs in a UserPromptSubmit hook on EVERY prompt must be fast + deterministic + testable, not
    # DB-dependent. `conn` is kept for call-site back-compat but intentionally unused. (Validated by
    # tests/test_substance_calibration.py against the user's frozen labels.)
    _ = conn
    return {"size": FULL if s >= _FULL_SCORE else BUD, "why": why, "score": s}
