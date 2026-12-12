"""LAW 4 — the edit-guardrail PostToolUse hook: block a syntactically-broken edit, fail-open on everything
else. Tests the real deploy/ script end-to-end via subprocess (it's a standalone hook, not the package)."""

import json
import os
import subprocess
import sys

HOOK = os.path.join(os.path.dirname(__file__), "..", "..", "deploy", "edit-guardrail-hook.py")


def _run(tool, path):
    payload = json.dumps({"tool_name": tool, "tool_input": {"file_path": str(path)}})
    p = subprocess.run([sys.executable, HOOK], input=payload, capture_output=True, text=True, timeout=20)
    assert p.returncode == 0, "hook must always exit 0 (fail-open, never a hard error)"
    return p.stdout.strip()


def _blocks(out):
    """A real PostToolUse feedback: hookSpecificOutput.additionalContext carrying the error.
    (decision:block is a no-op on PostToolUse — the tool already ran — so we must use this channel.)"""
    if not out:
        return False
    hso = json.loads(out).get("hookSpecificOutput") or {}
    return hso.get("hookEventName") == "PostToolUse" and bool(hso.get("additionalContext"))


def _feedback_text(out):
    return json.loads(out)["hookSpecificOutput"]["additionalContext"]


def test_blocks_broken_python(tmp_path):
    f = tmp_path / "x.py"
    f.write_text("def f(:\n    pass\n")
    out = _run("Edit", f)
    assert _blocks(out) and "SyntaxError" in out and "x.py:1" in out


def test_blocks_broken_json(tmp_path):
    f = tmp_path / "x.json"
    f.write_text('{"a": 1,}\n')
    assert _blocks(_run("Write", f))


def test_passes_good_python(tmp_path):
    f = tmp_path / "ok.py"
    f.write_text("def f():\n    return 1\n")
    assert _run("Edit", f) == ""  # silent pass


def test_passes_good_json(tmp_path):
    f = tmp_path / "ok.json"
    f.write_text('{"a": 1}\n')
    assert _run("Write", f) == ""


def test_failopen_unknown_ext(tmp_path):
    f = tmp_path / "note.txt"
    f.write_text("prose that no checker covers")
    assert _run("Write", f) == ""


def test_ignores_non_edit_tool(tmp_path):
    f = tmp_path / "x.py"
    f.write_text("def f(:\n")  # broken, but Read must not trigger the guardrail
    assert _run("Read", f) == ""


def test_failopen_missing_file(tmp_path):
    assert _run("Edit", tmp_path / "nope.py") == ""


def test_failopen_malformed_stdin():
    p = subprocess.run([sys.executable, HOOK], input="not json", capture_output=True, text=True, timeout=20)
    assert p.returncode == 0 and p.stdout.strip() == ""


def test_no_false_block_on_modern_syntax(tmp_path):
    # match/case (3.10+) + PEP 695 type alias (3.12+) are VALID under a modern interpreter — must NOT block.
    f = tmp_path / "modern.py"
    f.write_text("type Alias = int\n\ndef g(x):\n    match x:\n        case 1:\n            return Alias\n")
    assert _run("Edit", f) == "", "valid modern syntax must not be false-blocked"


def test_uses_project_venv_interpreter(tmp_path):
    # A file under a project with a .venv should be checked via that venv's interpreter (subprocess branch),
    # not the hook's own. Symlink a fake venv python to this interpreter and confirm a break still blocks.
    venv_py = tmp_path / ".venv" / "bin" / "python"
    venv_py.parent.mkdir(parents=True)
    try:
        venv_py.symlink_to(sys.executable)
    except OSError:
        import shutil
        shutil.copy(sys.executable, venv_py)
    sub = tmp_path / "pkg"
    sub.mkdir()
    f = sub / "broken.py"
    f.write_text("def f(:\n    pass\n")
    assert _blocks(_run("Edit", f)), "must still catch a break via the project interpreter"
