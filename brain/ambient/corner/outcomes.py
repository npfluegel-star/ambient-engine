"""Per-technique session outcome: "miss" | "good" | "na".

The detectors answer "did the anti-pattern fire?" (a miss). The reach-engine also needs
to know when the user did the move *right* — that's how a technique earns its way to
`internalized`. Each outcome fn classifies one session for one technique:

- "miss": the anti-pattern fired (coaching opportunity).
- "good": the technique's context was present AND the user did the higher-rung move.
- "na":  the context wasn't present — the technique doesn't apply this session.
"""

from __future__ import annotations

from .detectors import (
    WIDE_FILES, Session, _BEHAVIOR_RE, _COMMIT_RE, _EVAL_RE, _TEST_PATH_RE, _TEST_RE,
    _is_code, _touched_test_file, d_stop_flogging,
)


def outcome_fanout(s: Session) -> str:
    n = len(s.files_edited)
    if n < WIDE_FILES:
        return "na"
    return "good" if (s.n_agent > 0 or s.plan_used) else "miss"


def outcome_verify(s: Session) -> str:
    commits = [c for _, c in s.bash_commands if _COMMIT_RE.search(c)]
    code = [f for f in s.files_edited if _is_code(f)]
    if not commits or not code:
        return "na"
    tested = (any(_TEST_RE.search(c) for _, c in s.bash_commands)
              or _touched_test_file(s.files_edited))
    return "good" if tested else "miss"


def outcome_eval(s: Session) -> str:
    bf = [f for f in s.files_edited
          if _is_code(f) and _BEHAVIOR_RE.search(f) and not _TEST_PATH_RE.search(f)]
    if len(bf) < 2:
        return "na"
    has_eval = (any(_EVAL_RE.search(f) for f in s.files_edited)
                or any(_EVAL_RE.search(c) for _, c in s.bash_commands))
    return "good" if has_eval else "miss"


def outcome_flogging(s: Session) -> str:
    # No clean "good" signal (we can't see a graceful recovery cheaply), so it's
    # miss-or-na: it never auto-internalizes, which is fine for a low-recall debrief tech.
    return "miss" if d_stop_flogging(s) else "na"


OUTCOME_FN = {
    "subagent-fan-out": outcome_fanout,
    "verify-before-commit": outcome_verify,
    "build-an-eval": outcome_eval,
    "stop-flogging-a-stuck-model": outcome_flogging,
}


def outcomes(s: Session) -> dict[str, str]:
    return {name: fn(s) for name, fn in OUTCOME_FN.items()}
