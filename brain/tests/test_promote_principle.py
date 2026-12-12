"""The memory-layer audited writer (promote_principle.py) — the second single audited writer.

Lives outside the package (in the memory dir), so we load it by file path. Locks in the
blast-radius guarantees: path-traversal is refused, no-clobber/collision/schema hold, and the
memory tree is only ever touched through this writer.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

_PP = Path.home() / ".claude/projects/-Users-you/memory/promote_principle.py"
if not _PP.is_file():
    # The writer lives in the developer's private Claude memory dir, not in this repo.
    pytest.skip("promote_principle.py not installed on this machine", allow_module_level=True)


def _load():
    # Don't write a __pycache__ into the user's real memory dir when loading the script by path.
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("promote_principle", _PP)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pp = _load()

VALID = """---
name: {name}
description: "A measured driving style worth keeping"
metadata:
  node_type: memory
  type: feedback
  originSessionId: 4d73bdda-8db9-4be6-85f3-58aab62c803f
---

The rule, grounded in 18/20 measured sessions.

**Why:** Committing unverified code ships regressions.

**How to apply:** Run tests before commit. See [[ambient-project]].
"""


def _stage(root: Path, name: str, text: str):
    d = root / ".pending-principles" / name
    d.mkdir(parents=True)
    (d / f"{name}.md").write_text(text)


def _root(tmp_path: Path) -> Path:
    (tmp_path / "MEMORY.md").write_text("# Memory Index\n")
    return tmp_path


@pytest.mark.parametrize("name,ok", [
    ("feedback-verify-before-commit", True),
    ("design-present-mockups", True),
    ("a", True),
    ("../../../../tmp/pwned", False),
    ("/etc/cron.d/evil", False),
    ("has/slash", False),
    ("..", False),
    ("", False),
    ("Upper-Case", False),
    ("under_score", False),
    ("x" * 65, False),
])
def test_safe_name(name, ok):
    assert pp.safe_name(name) is ok


def test_promote_refuses_path_traversal_and_writes_nothing(tmp_path):
    root = _root(tmp_path)
    # even with a real staged draft under a traversal name, promote must refuse before writing
    assert pp.promote("../../../../tmp/pwned-evil", str(root), False) == 1
    assert not (Path("/tmp/pwned-evil.md")).exists()
    # MEMORY.md untouched
    assert (root / "MEMORY.md").read_text() == "# Memory Index\n"


def test_promote_happy_path(tmp_path):
    root = _root(tmp_path)
    name = "feedback-verify-before-commit"
    _stage(root, name, VALID.format(name=name))
    assert pp.promote(name, str(root), False) == 0
    assert (root / f"{name}.md").exists()
    assert name in (root / "MEMORY.md").read_text()
    assert "promote-principle" in (root / "CHANGELOG.md").read_text()
    assert not (root / ".pending-principles" / name).exists()


def test_promote_refuses_clobber(tmp_path):
    root = _root(tmp_path)
    name = "feedback-x"
    (root / f"{name}.md").write_text("already here")
    _stage(root, name, VALID.format(name=name))
    assert pp.promote(name, str(root), False) == 1
    assert (root / f"{name}.md").read_text() == "already here"


def test_promote_refuses_bad_schema(tmp_path):
    root = _root(tmp_path)
    name = "feedback-bad"
    bad = VALID.format(name=name).replace("**How to apply:** Run tests before commit. See [[ambient-project]].", "")
    _stage(root, name, bad)
    assert pp.promote(name, str(root), False) == 1
    assert not (root / f"{name}.md").exists()


def test_promote_refuses_name_mismatch(tmp_path):
    root = _root(tmp_path)
    _stage(root, "feedback-a", VALID.format(name="feedback-b"))  # frontmatter name != stem
    assert pp.promote("feedback-a", str(root), False) == 1


def test_validate_flags_malformed(tmp_path):
    root = _root(tmp_path)
    (root / "feedback-broken.md").write_text(
        '---\nname: feedback-broken\ndescription: ""\nmetadata:\n  node_type: memory\n'
        '  type: feedback\n  originSessionId: bad\n---\nno sections\n')
    assert pp.cmd_validate(str(root)) == 1


def test_validate_passes_clean(tmp_path):
    root = _root(tmp_path)
    name = "feedback-ok"
    (root / f"{name}.md").write_text(VALID.format(name=name))
    assert pp.cmd_validate(str(root)) == 0
