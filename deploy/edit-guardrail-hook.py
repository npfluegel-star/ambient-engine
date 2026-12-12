#!/usr/bin/env python3
"""Claude Code PostToolUse hook — LAW 4: inline backpressure at the edit boundary.

After an Edit/Write/MultiEdit, run the CHEAPEST correctness check (a parse/syntax check of the file that was
just written) and, if it FAILS, feed the exact error back to the model so it fixes the break BEFORE that
broken state is baked into the transcript. This is SWE-agent's most-cited guardrail (reject an edit that
doesn't parse, ~3pts) pulled inline — the Standard's FLOOR ("don't ship broken") enforced at the edit
boundary instead of only at "done".

Scope on purpose: SYNTAX/PARSE only — never lint opinions, never full type-check/tests (too slow, too
opinionated, would tax every edit). SAFETY: fail-open — any unknown filetype, missing tool, timeout, or
internal error → exit 0, never block. A parse check must be nearly free (<~1s); we do Python/JSON in-process
(no subprocess, no .pyc) and shell/JS via a short-timeout subprocess.
"""

import json
import os
import subprocess
import sys

_EDIT_TOOLS = {"Edit", "Write", "MultiEdit"}
_TIMEOUT = 5  # seconds; a parse check that takes longer is not worth blocking on


def _py_interpreter(path: str) -> str:
    """Prefer the PROJECT's own interpreter (nearest .venv/venv walking up from the file) so version-
    specific but VALID syntax — match/case (3.10+), PEP 695 generics / `type X = ...` (3.12+) — is judged
    against the version the project actually targets, not whatever `python3` the hook happened to resolve.
    A mismatched (older) hook interpreter would otherwise false-block valid modern code. Falls back to this
    process's interpreter when no project venv is found."""
    d = os.path.dirname(os.path.abspath(path))
    while True:
        for rel in (".venv/bin/python", ".venv/bin/python3", "venv/bin/python", "venv/bin/python3"):
            cand = os.path.join(d, rel)
            if os.path.isfile(cand):
                return cand
        parent = os.path.dirname(d)
        if parent == d:
            return sys.executable
        d = parent


def _check(path: str):
    """Return an error string if the file fails a fast syntax/parse check, else None.
    None also means "no cheap checker for this filetype" — i.e. fail-open."""
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".py", ".pyi"):
            py = _py_interpreter(path)
            if os.path.abspath(py) != os.path.abspath(sys.executable):
                # Check under the project's interpreter (matches its target version) — subprocess, contained.
                return _subproc(
                    [py, "-c", "import sys; compile(open(sys.argv[1]).read(), sys.argv[1], 'exec')", path],
                    path)
            src = open(path, encoding="utf-8", errors="replace").read()
            try:
                compile(src, path, "exec")          # parse only — does NOT execute the module
            except SyntaxError as e:
                return f"{e.__class__.__name__}: {e.msg} ({os.path.basename(path)}:{e.lineno})"
            except ValueError as e:
                return f"invalid source: {e} ({os.path.basename(path)})"   # e.g. null bytes
            return None
        if ext == ".json":
            try:
                json.load(open(path, encoding="utf-8", errors="replace"))
            except ValueError as e:
                return f"Invalid JSON: {e} ({os.path.basename(path)})"
            return None
        if ext in (".js", ".mjs", ".cjs"):
            return _subproc(["node", "--check", path], path)
        if ext in (".sh", ".bash"):
            return _subproc(["bash", "-n", path], path)
    except Exception:
        return None  # any internal error → fail-open
    return None  # unknown filetype → fail-open (e.g. .ts needs project tsc; too heavy for v1)


def _subproc(cmd, path):
    """Run a syntax-check command; return its stderr on failure, None on success or if the tool is absent."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=_TIMEOUT)
    except (FileNotFoundError, subprocess.TimeoutExpired, Exception):
        return None  # tool missing or too slow → fail-open, never block
    if p.returncode != 0:
        msg = (p.stderr or p.stdout or "syntax error").strip().splitlines()
        return f"{os.path.basename(path)}: " + (msg[-1] if msg else "syntax error")
    return None


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        sys.exit(0)
    if data.get("tool_name") not in _EDIT_TOOLS:
        sys.exit(0)
    path = (data.get("tool_input") or {}).get("file_path")
    if not path or not os.path.isfile(path):
        sys.exit(0)
    err = _check(path)
    if err:
        # PostToolUse fires AFTER the edit applied, so `decision:block` is a NO-OP here (it's only honored on
        # pre-action events). The supported feedback channel is `hookSpecificOutput.additionalContext` — it
        # surfaces the error to the model, which then fixes the file. Non-forcing by design (fail-open ethos).
        try:
            print(json.dumps({
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    "additionalContext": (
                        f"[Ambient — edit guardrail] The edit you just made breaks the file's syntax:\n"
                        f"  {err}\n"
                        f"Fix it now before continuing — a broken file must not enter the working state."
                    ),
                },
            }))
        except Exception:
            pass
    sys.exit(0)


if __name__ == "__main__":
    main()
