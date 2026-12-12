"""Objective FLOOR checks — the DETERMINISTIC tier of the user's Standard (LAW 1: oracle-first).

The redline/ceiling patterns are judged by a consumer's LLM. These are the opposite: grep-level auto-fails
that need NO judgment — given a unified diff, the pattern is present or it isn't. They make the cheapest,
least-arguable redlines machine-anchored, so the Standard's floor doesn't rest entirely on LLM taste. A
consumer runs `ambient standard --check <diff>` and treats a hit as a floor match (fail) unless it can cite
a concrete reason the hit is legitimate (a scoped-out, tracked follow-up; a test intentionally relocated).

Two checks, chosen for LOW false-positive rate:
  - oracle-weakened: a grader path (tests/fixtures/golden/spec) LOSES an assertion or a test — unambiguous.
  - placeholder-added: the diff ADDS a TODO/FIXME/stub/NotImplementedError — a half-measure signal at "done".
"""

import re

_PLACEHOLDER = re.compile(r"\b(TODO|FIXME|XXX|HACK|NotImplementedError|placeholder|stub)\b", re.I)
_GRADER_PATH = re.compile(
    r"(^|/)(tests?/|test_|conftest|[^/]*_test\.|spec[s]?/|fixtures?/|golden|snapshots?/|testdata)", re.I)
_ORACLE_LINE = re.compile(r"\bassert\b|\bexpect\s*\(|(^|\s)def\s+test_")


def _diff_lines(diff_text: str):
    """Yield (path, sign, content) for the added/removed content lines of a unified diff.
    sign is '+' or '-'; the file/hunk headers (+++/---) are consumed, not yielded.

    Removed ('-') lines are attributed to the OLD path (`--- a/...`), added ('+') lines to the NEW path
    (`+++ b/...`). This matters for a whole-file DELETION, where `+++ /dev/null` — using it for the removed
    lines would hide the worst oracle-weakening (deleting an entire test file). The `--- a/tests/...` header
    still names the deleted file, so its removed asserts are correctly flagged."""
    old_path = new_path = None
    for ln in diff_text.splitlines():
        if ln.startswith("--- "):
            p = ln[4:].strip()
            old_path = p[2:] if p.startswith("a/") else p
            continue
        if ln.startswith("+++ "):
            p = ln[4:].strip()
            new_path = p[2:] if p.startswith("b/") else p
            continue
        if ln.startswith("+"):
            yield new_path, "+", ln[1:]
        elif ln.startswith("-"):
            yield old_path, "-", ln[1:]


def check(diff_text: str) -> list[dict]:
    """Return the objective floor hits in a unified diff (empty = clean). Deterministic; no judgment."""
    placeholders, weakened = [], []
    for path, sign, content in _diff_lines(diff_text or ""):
        if sign == "+" and _PLACEHOLDER.search(content):
            placeholders.append({"path": path, "line": content.strip()[:100]})
        elif sign == "-" and path and _GRADER_PATH.search(path) and _ORACLE_LINE.search(content):
            weakened.append({"path": path, "line": content.strip()[:100]})
    hits = []
    if weakened:
        hits.append({"id": "oracle-weakened",
                     "why": "a grader path lost an assertion or test — the oracle was weakened",
                     "evidence": weakened[:6]})
    if placeholders:
        hits.append({"id": "placeholder-added",
                     "why": "adds a placeholder/TODO/stub — a half-measure at 'done'",
                     "evidence": placeholders[:6]})
    return hits


def check_text(diff_text: str) -> str:
    """Human/agent-readable rendering of check() for the `ambient standard --check` CLI."""
    hits = check(diff_text)
    if not hits:
        return "## FLOOR (objective) — clean (no deterministic auto-fail matched)"
    out = ["## FLOOR (objective) — deterministic auto-fail MATCHED (fail unless you can cite why it's legit):"]
    for h in hits:
        out.append(f"- [{h['id']}] {h['why']}")
        for e in h["evidence"]:
            out.append(f"    {e['path']}: {e['line']}")
    return "\n".join(out)
