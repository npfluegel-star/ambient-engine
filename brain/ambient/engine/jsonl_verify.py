"""Authoritative state from the raw session log (Deeper Dream, Pillar 6).

An agent's stop-report ("I ran the tests, edited sol.py, all green") is UNTRUSTED self-report — the same class
of thing the whole verification stack refuses to take on faith. But its Claude Code session JSONL is the ground
truth: which tools it ACTUALLY called (Edit/Write with which file, Bash with which command) AND what the tool
RESULTS were. This reads that log and cross-checks a claimed action against it, so a hallucinated or over-claimed
'done' is caught by evidence. The technique (pkarnal): verify what an agent DID from its raw log, not its words.

Crucially, a claim of "tests passed" is only corroborated if a test RUNNER actually ran AND its result shows no
failure (the tool_result / is_error is read, not just the command). Model-free; reuses the CC transcript
conventions from ambient.enrich.claude_code (incl. the notebook_path fallback). Read-only.
"""

from __future__ import annotations

import json
import re

_EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
# an actual test RUNNER invocation — NOT a bare "test" (which matches filenames like `cat test.py`).
_TEST_RUNNER = re.compile(
    r"\bpytest\b|-m\s+pytest|\bgo test\b|\bcargo test\b|npm(\s+run)?\s+test|\byarn\s+test\b|\bjest\b|"
    r"-m\s+unittest|\btox\b|make\s+(test|check)|hatch\s+run|\bnose2?\b|\brspec\b|\bphpunit\b|\bctest\b", re.I)
_FAILURE = re.compile(r"\b\d+\s+failed\b|\bFAILED\b|\bfailures?\b=[1-9]|Traceback|\bError\b|assert", re.I)


def _content_blocks(msg: dict):
    inner = msg.get("message") if isinstance(msg.get("message"), dict) else msg
    c = inner.get("content")
    return c if isinstance(c, list) else []


def _result_text(block: dict) -> str:
    c = block.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(b.get("text", "") for b in c if isinstance(b, dict))
    return ""


def extract_actions(transcript_path: str) -> dict:
    """Parse a CC session JSONL → the AUTHORITATIVE action record: files edited/written, bash commands run,
    whether a test RUNNER ran, and whether the tests PASSED (its tool_result showed no failure)."""
    edits: list[str] = []
    bash: list[str] = []
    test_ids: dict[str, str] = {}            # tool_use_id -> the test command
    results: dict[str, tuple] = {}           # tool_use_id -> (is_error, result_text)
    try:
        lines = open(transcript_path, encoding="utf-8", errors="replace").read().splitlines()
    except Exception:
        return {"edits": [], "bash": [], "tests_run": False, "tests_passed": False,
                "passing_test_commands": [], "readable": False}
    for line in lines:
        try:
            msg = json.loads(line)
        except Exception:
            continue
        for b in _content_blocks(msg):
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "tool_use":
                name, inp = b.get("name"), (b.get("input") or {})
                if name in _EDIT_TOOLS:
                    fp = inp.get("file_path") or inp.get("notebook_path")   # NotebookEdit uses notebook_path
                    if fp:
                        edits.append(fp)
                elif name == "Bash" and inp.get("command"):
                    cmd = inp["command"]
                    bash.append(cmd)
                    if _TEST_RUNNER.search(cmd):
                        test_ids[b.get("id")] = cmd
            elif t == "tool_result":
                results[b.get("tool_use_id")] = (bool(b.get("is_error")), _result_text(b))

    tests_run = bool(test_ids)
    # passed = every test runner HAS a captured result showing NO failure. A missing result → NOT confirmed
    # passed (conservative — never corroborate "green" without seeing the outcome). is_error / failure markers → fail.
    def _passed(tid: str) -> bool:
        return tid in results and not results[tid][0] and not _FAILURE.search(results[tid][1])

    tests_passed = tests_run and all(_passed(tid) for tid in test_ids)
    # The commands that ran AND whose captured result showed no failure. Surfaced so a caller can ask the
    # sharper question — not merely "did SOMETHING green run?" but "did the thing I sealed as the grader
    # run?" Without this, `pytest tests/test_trivial.py` corroborates a claim about any oracle at all.
    passing_test_commands = [cmd for tid, cmd in test_ids.items() if _passed(tid)]
    return {"edits": sorted(set(edits)), "bash": bash, "tests_run": tests_run,
            "tests_passed": tests_passed, "passing_test_commands": passing_test_commands,
            "readable": True}


def _edited_match(claimed: str, edits: list[str]) -> bool:
    """Path-boundary match — 'sol.py' matches '/proj/sol.py' but NOT 'resolver.py'."""
    c = claimed.strip()
    return any(e == c or e.endswith("/" + c) or e.rsplit("/", 1)[-1] == c for e in edits)


def verify(transcript_path: str, claimed: dict) -> dict:
    """Cross-check an agent's CLAIMS against the transcript. claimed: {"tests_run": bool, "edited": [<paths>]}.
    A `tests_run: True` claim is corroborated only if a test runner actually ran AND its result shows the tests
    PASSED (not merely that a command executed). An uncorroborated claim = a red flag (over-claimed 'done')."""
    acts = extract_actions(transcript_path)
    out: dict = {"actions": acts, "all_corroborated": True}
    if "tests_run" in claimed:
        ok = (not claimed["tests_run"]) or (acts["tests_run"] and acts["tests_passed"])
        out["tests_run"] = {"claimed": claimed["tests_run"], "ran": acts["tests_run"],
                            "passed": acts["tests_passed"], "corroborated": ok}
        out["all_corroborated"] &= ok
    if "edited" in claimed:
        out["edited"] = [{"file": f, "corroborated": _edited_match(f, acts["edits"])} for f in claimed["edited"]]
        out["all_corroborated"] &= all(e["corroborated"] for e in out["edited"])
    return out
