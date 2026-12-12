"""Positive driving-style detectors — the inverse of the Corner's anti-pattern detectors.

A style is a durable move the user reliably makes when its context is present. We reuse the
Corner's per-session outcome classifiers (`corner/outcomes.py`: good | miss | na) verbatim —
"good" means the user did the higher-rung move this session — and add a couple of positive-only
detectors. The miner (drive/mine.py) aggregates these across MANY sessions: a technique that
is "good" consistently over enough applicable sessions IS a style, grounded in measured facts.

Every classifier returns one of "good" | "miss" | "na" for one parsed Session. No model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from ambient.corner import outcomes as _outcomes
from ambient.corner.detectors import (
    _COMMIT_RE, _TEST_RE, _is_code, Session, d_stop_flogging,
)

# --- shared feature helpers ----------------------------------------------------------

_RESEARCH_TOOLS = ("Read", "Grep", "Glob")
RESEARCH_MIN = 3        # Read/Grep/Glob calls before the first edit to count as "researched first"
SEARCH_HEAVY = 5        # read-ish calls that mark a search-heavy session
MEASURE_MIN_FILES = 3   # a change substantial enough to be worth checkpointing/committing in parts


def _code_edit_idxs(s: Session) -> list[int]:
    return [t.idx for t in s.tool_calls
            if t.name in ("Edit", "Write") and _is_code((t.input or {}).get("file_path", ""))]


def _research_idxs(s: Session) -> list[int]:
    return [t.idx for t in s.tool_calls if t.name in _RESEARCH_TOOLS]


# --- new positive-only detectors -----------------------------------------------------

# A prompt that signals a bug/fix task. Deliberately broad; the "na" gate (needs a code
# edit too) keeps precision up.
_FIX_RE = re.compile(
    r"\b(bug|fix|fixes|fixed|broken|breaks?|failing|fails?|crash(?:e[sd])?|"
    r"regression|doesn'?t work|not work|error)\b", re.I)


def outcome_reproduce_before_fix(s: Session) -> str:
    """good = on a bug/fix session, a test/repro ran BEFORE the first code edit.

    na  = no fix-shaped prompt, or no code edit (the technique doesn't apply).
    miss = edited code to fix without reproducing/testing first.
    """
    if not any(_FIX_RE.search(p) for p in s.user_prompts):
        return "na"
    edits = _code_edit_idxs(s)
    if not edits:
        return "na"
    first_edit = min(edits)
    tested_first = any(idx < first_edit and _TEST_RE.search(cmd) for idx, cmd in s.bash_commands)
    return "good" if tested_first else "miss"


def outcome_research_before_build(s: Session) -> str:
    """good = ≥RESEARCH_MIN Read/Grep/Glob calls before the first code edit (understood first).
    na = no code edit; miss = dove straight into editing with little/no investigation."""
    edits = _code_edit_idxs(s)
    if not edits:
        return "na"
    reads_before = sum(1 for i in _research_idxs(s) if i < min(edits))
    return "good" if reads_before >= RESEARCH_MIN else "miss"


def outcome_checkpoint_with_tests(s: Session) -> str:
    """good = a test ran BETWEEN the first and last code edit (iterative verification).
    na = <2 code edits or no test run; miss = tests only at the ends, not interspersed."""
    edits = _code_edit_idxs(s)
    tests = [i for i, c in s.bash_commands if _TEST_RE.search(c)]
    if len(edits) < 2 or not tests:
        return "na"
    lo, hi = min(edits), max(edits)
    return "good" if any(lo < i < hi for i in tests) else "miss"


def outcome_incremental_commits(s: Session) -> str:
    """good = ≥2 git commits on a substantial (≥MEASURE_MIN_FILES code files) change (checkpointed).
    na = no commit or a small change; miss = one mega-commit for a substantial change."""
    # `--amend` rewrites the previous commit — it is NOT a new checkpoint, so it must not count
    # toward "≥2 commits" (else one amended commit false-fires as incremental).
    commits = [i for i, c in s.bash_commands if _COMMIT_RE.search(c) and "--amend" not in c]
    n_code = len([f for f in s.files_edited if _is_code(f)])
    if not commits or n_code < MEASURE_MIN_FILES:
        return "na"
    return "good" if len(commits) >= 2 else "miss"


def outcome_subagents_for_search(s: Session) -> str:
    """good = on a search-heavy session (≥SEARCH_HEAVY Read/Grep/Glob), delegated to a subagent.
    na = not search-heavy; miss = ground through the search manually with no Agent."""
    if len(_research_idxs(s)) < SEARCH_HEAVY:
        return "na"
    return "good" if s.n_agent >= 1 else "miss"


def outcome_dont_thrash(s: Session) -> str:
    """good = a multi-prompt session with NO run of 3+ near-identical prompts (changed the shape
    when stuck instead of re-asking). na = too few prompts; miss = stop-flogging fired."""
    subst = [p for p in s.user_prompts if len(p.split()) >= 3]
    if len(subst) < 3:
        return "na"
    return "miss" if d_stop_flogging(s) else "good"


# --- the style registry --------------------------------------------------------------

@dataclass(frozen=True)
class StyleTechnique:
    name: str                         # signature stem, e.g. "reproduce-before-fix"
    rung: int
    outcome_fn: Callable[[Session], str]
    label: str                        # hand-authored one-line principle (the fail-open phrasing)
    hint: str                         # what the measured evidence means, for the interactive phraser
    kind: str = "style"


# Reuse the Corner's outcome classifiers for the shared techniques; add the positive-only one.
# stop-flogging is intentionally excluded: it has no "good" signal (miss-or-na), so it can't be
# a positive style.
STYLE_TECHNIQUES: list[StyleTechnique] = [
    StyleTechnique(
        "subagent-fan-out", 4, _outcomes.outcome_fanout,
        "On a wide change, fan out to parallel subagents (or plan mode) instead of one linear thread.",
        "the user spawned Agent subagents / used plan mode when editing many files at once."),
    StyleTechnique(
        "verify-before-commit", 3, _outcomes.outcome_verify,
        "Run the tests before committing code — never commit code you haven't verified.",
        "the user ran a test suite (or touched a test file) in sessions where he committed code."),
    StyleTechnique(
        "build-an-eval", 5, _outcomes.outcome_eval,
        "When changing a behavior-bearing system, build an eval that proves it got better — not just not-broken.",
        "the user created an eval/benchmark/backtest artifact when changing prompt/ranking/detection code."),
    StyleTechnique(
        "reproduce-before-fix", 3, outcome_reproduce_before_fix,
        "Reproduce a bug with a failing test before touching the code to fix it.",
        "On bug/fix sessions the user ran a test/repro before the first code edit."),
    StyleTechnique(
        "research-before-build", 4, outcome_research_before_build,
        "Investigate the code (read/grep) to understand it before you start editing.",
        "the user made several Read/Grep/Glob calls before the first code edit."),
    StyleTechnique(
        "checkpoint-with-tests", 4, outcome_checkpoint_with_tests,
        "Run the tests iteratively DURING a change, not just at the end — checkpoint as you go.",
        "A test ran between the first and last code edit (iterative verification)."),
    StyleTechnique(
        "incremental-commits", 3, outcome_incremental_commits,
        "Break a substantial change into several small commits, not one mega-commit.",
        "the user made ≥2 git commits on a multi-file change."),
    StyleTechnique(
        "subagents-for-search", 4, outcome_subagents_for_search,
        "When a session is search-heavy, delegate exploration to parallel subagents.",
        "the user spawned a subagent on a session with lots of Read/Grep/Glob."),
    StyleTechnique(
        "dont-thrash", 5, outcome_dont_thrash,
        "When the model gets stuck, change the SHAPE of the ask instead of re-prompting the same thing.",
        "No run of 3+ near-identical prompts on a multi-prompt session."),
]

TECHNIQUE_BY_NAME = {t.name: t for t in STYLE_TECHNIQUES}
