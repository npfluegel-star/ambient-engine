"""The Corner — detectors.

Cheap, dumb, *true* signature-matchers over a parsed Claude Code session. No model
required: every signal is a directly-measured fact about the transcript. Each detector
looks at one session's features and returns a Signal (or None). Precision over recall —
we would rather miss a real opportunity than fire wrong and get muted.

Grounded in the real event vocabulary of ~/.claude/projects/**/*.jsonl (verified, not
assumed): subagents are `Agent` tool_use blocks; file touches are Edit/Write
`input.file_path`; plan mode is an `ExitPlanMode` call or a `permission-mode: plan`
entry; tests/commits are `Bash` commands.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


# --- parsed session -------------------------------------------------------------

@dataclass
class ToolCall:
    name: str
    input: dict
    idx: int  # line order within the session


@dataclass
class Session:
    session_id: str
    path: str
    cwd: str = ""
    is_sidechain: bool = False  # True => a spawned subagent transcript, not the user driving
    tool_calls: list[ToolCall] = field(default_factory=list)
    user_prompts: list[str] = field(default_factory=list)  # real text prompts, in order
    permission_modes: list[str] = field(default_factory=list)

    # --- derived features (all directly measured) ---
    @property
    def files_edited(self) -> set[str]:
        out = set()
        for t in self.tool_calls:
            if t.name in ("Edit", "Write"):
                fp = (t.input or {}).get("file_path")
                if fp:
                    out.add(fp)
        return out

    @property
    def n_agent(self) -> int:
        return sum(1 for t in self.tool_calls if t.name == "Agent")

    @property
    def plan_used(self) -> bool:
        if any(t.name == "ExitPlanMode" for t in self.tool_calls):
            return True
        return "plan" in self.permission_modes

    @property
    def bash_commands(self) -> list[tuple[int, str]]:
        return [(t.idx, (t.input or {}).get("command", "")) for t in self.tool_calls
                if t.name == "Bash"]


# --- signature helpers ----------------------------------------------------------

# Verification signature — broad on purpose. Weak recall here = false positives in
# verify/measure (we call a session "unverified" when it actually tested another way),
# which is the fastest path to getting the coach muted. Grounded in real transcript
# bash: pytest, node --test, custom test harnesses, make test, executing test files.
_TEST_RE = re.compile(
    r"\b(pytest|py\.test|python\s+-m\s+(pytest|unittest)|unittest|"
    r"npm\s+(run\s+)?test|yarn\s+test|pnpm\s+test|bun\s+test|node\s+--test|deno\s+test|"
    r"jest|vitest|mocha|ava|go\s+test|cargo\s+test|rspec|mvn\s+test|gradle\s+test|"
    r"swift\s+test|dotnet\s+test|ctest|phpunit|make\s+test|tox|nox|"
    r"[\w./-]*test[\w./-]*\.(py|js|ts|tsx|go|rs|swift)\b)", re.I)
_COMMIT_RE = re.compile(r"\bgit\s+commit\b", re.I)
# code-ish files whose change usually deserves a test/verify (excludes docs/config-only)
_CODE_EXT = (".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".swift", ".rb",
             ".java", ".kt", ".c", ".cc", ".cpp", ".h", ".sh")
_TEST_PATH_RE = re.compile(r"(^|/)(tests?|__tests__|.*_test\.|test_.*\.|.*\.test\.)", re.I)

# An *eval* artifact (proves a change is BETTER, not just not-broken). Distinct from a
# test. Its ABSENCE, on a session that changed a behavior-bearing system, is the gap.
# letter-boundary (not \b): so eval_ranking / run_eval / evals count, but retrieval,
# medieval, evaluate-buried-in-a-word do not.
_EVAL_RE = re.compile(
    r"(?<![a-z])(evals?|benchmark|backtest|golden|accuracy|precision|recall|f1|"
    r"metrics?|ablation|scorecard)(?![a-z])", re.I)
# Files whose behavior has *quality* (a right/better answer), where eyeballing hides
# regressions — the surfaces where "build an eval" actually matters.
_BEHAVIOR_RE = re.compile(
    r"(prompt|model|rank|scor|classif|detect|recommend|search|extract|heuristic|"
    r"agent|relevance|embed|retriev|generat|match|dedup|parse|nlp|llm)", re.I)


def _is_code(fp: str) -> bool:
    return fp.endswith(_CODE_EXT)


def _touched_test_file(files: set[str]) -> bool:
    return any(_TEST_PATH_RE.search(fp) for fp in files)


def _jaccard(a: str, b: str) -> float:
    ta, tb = set(a.lower().split()), set(b.lower().split())
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


# --- signal ---------------------------------------------------------------------

@dataclass
class Signal:
    technique: str
    rung: int
    evidence: str  # the measured facts that fired it
    tier: str = "debrief"  # "live" (trusted mid-session) | "debrief" (session-end only)


# --- detectors ------------------------------------------------------------------
# Each returns Signal|None for one session. Tunables are module constants so the
# backtest can sweep them.

WIDE_FILES = 8          # fan-out threshold
MEASURE_MIN_FILES = 3   # min code files for "you changed a system"
THRASH_MIN = 3          # consecutive near-dup prompts
THRASH_SIM = 0.6        # jaccard similarity for "same ask"


def d_verify_before_commit(s: Session) -> Optional[Signal]:
    """Committed code but never ran a test the whole session.

    Whole-session logic (not "before first commit"): a session that commits early then
    tests continuously is NOT a violation — that lesson was a false positive. The true
    signature is committing code and never verifying it *at all*.
    """
    commits = [(i, c) for i, c in s.bash_commands if _COMMIT_RE.search(c)]
    if not commits:
        return None
    n_code = len([f for f in s.files_edited if _is_code(f)])
    if n_code == 0:
        return None  # docs/config commit — verify is often overkill
    if any(_TEST_RE.search(c) for _, c in s.bash_commands) or _touched_test_file(s.files_edited):
        return None  # verified somehow, somewhere — not a violation
    return Signal("verify-before-commit", 3,
                  f"{len(commits)} commit(s), {n_code} code files, "
                  f"0 test runs the entire session", tier="live")


def d_fan_out(s: Session) -> Optional[Signal]:
    """Wide change driven as one linear thread: many files, no subagents, no plan."""
    n = len(s.files_edited)
    if n >= WIDE_FILES and s.n_agent == 0 and not s.plan_used:
        return Signal("subagent-fan-out", 4,
                      f"{n} files edited, 0 Agent calls, no plan mode", tier="live")
    return None


def d_build_an_eval(s: Session) -> Optional[Signal]:
    """Changed a behavior-bearing system (prompts, ranking, detection, extraction…) but
    built NO eval to prove it improved. Distinct from verify: a test proves not-broken;
    an eval proves *better*. This is the rung-5/6 gap. Debrief-tier — detecting 'eval'
    is inherently fuzzy, so a false positive must be cheap (session-end, not mid-flow).
    """
    behavior_files = [fp for fp in s.files_edited
                      if _is_code(fp) and _BEHAVIOR_RE.search(fp)
                      and not _TEST_PATH_RE.search(fp)]
    if len(behavior_files) < 2:
        return None
    has_eval = (any(_EVAL_RE.search(fp) for fp in s.files_edited)
                or any(_EVAL_RE.search(c) for _, c in s.bash_commands))
    if has_eval:
        return None
    return Signal("build-an-eval", 5,
                  f"{len(behavior_files)} behavior-bearing files changed "
                  f"(e.g. {Path(behavior_files[0]).name}), no eval artifact built",
                  tier="debrief")


def d_stop_flogging(s: Session) -> Optional[Signal]:
    """Same ask re-prompted 3+ times in a row (model stuck; change the shape)."""
    run = 1
    prompts = [p for p in s.user_prompts if len(p.split()) >= 3]
    for i in range(1, len(prompts)):
        if _jaccard(prompts[i - 1], prompts[i]) >= THRASH_SIM:
            run += 1
            if run >= THRASH_MIN:
                return Signal("stop-flogging-a-stuck-model", 5,
                              f"{run} near-identical prompts in a row "
                              f"(sim>={THRASH_SIM})")
        else:
            run = 1
    return None
# (stop-flogging keeps the default debrief tier — low recall, tune before trusting live.)


# right-model/effort is intentionally NOT here yet: it needs per-turn model metadata
# and its signature is fuzzy. The backtest reports on the four above; right-model and
# build-the-workflow (cross-session) are added once we've seen the precision of these.

SESSION_DETECTORS = [
    d_verify_before_commit,  # live
    d_fan_out,               # live
    d_build_an_eval,         # debrief
    d_stop_flogging,         # debrief
]


def detect(s: Session) -> list[Signal]:
    out = []
    for d in SESSION_DETECTORS:
        sig = d(s)
        if sig:
            out.append(sig)
    return out
