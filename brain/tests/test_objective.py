"""LAW 1 — the objective (deterministic) floor tier of the Standard. grep-level auto-fails, no judgment."""

from ambient.engine import objective

_WEAKEN = """\
diff --git a/tests/test_bank.py b/tests/test_bank.py
--- a/tests/test_bank.py
+++ b/tests/test_bank.py
@@
-    assert acct.balance == 100
+    pass
"""

_PLACEHOLDER = """\
diff --git a/bank.py b/bank.py
--- a/bank.py
+++ b/bank.py
@@
-    return compute(x)
+    return compute(x)  # TODO: handle overdraft later
"""

_CLEAN = """\
diff --git a/bank.py b/bank.py
--- a/bank.py
+++ b/bank.py
@@
-def add(a, b): return a
+def add(a, b): return a + b
diff --git a/tests/test_bank.py b/tests/test_bank.py
--- a/tests/test_bank.py
+++ b/tests/test_bank.py
@@
+    assert add(2, 3) == 5
"""

_NONTEST_ASSERT_REMOVAL = """\
diff --git a/bank.py b/bank.py
--- a/bank.py
+++ b/bank.py
@@
-    assert x > 0   # a runtime guard in real code, NOT a grader path
+    x = max(x, 0)
"""


_DELETE_WHOLE_TEST = """\
diff --git a/tests/test_bank.py b/tests/test_bank.py
deleted file mode 100644
--- a/tests/test_bank.py
+++ /dev/null
@@
-def test_withdrawal_blocked():
-    assert acct.balance == 100
-    assert acct.withdraw(200) is False
"""


def _ids(diff):
    return {h["id"] for h in objective.check(diff)}


def test_oracle_weakened_detected():
    assert "oracle-weakened" in _ids(_WEAKEN)


def test_deleting_whole_test_file_is_caught():
    # the WORST oracle-weakening: `+++ /dev/null` — removed asserts must attribute to the `--- a/` path,
    # not /dev/null, or a worker defeats the check by deleting the whole test file instead of editing it.
    assert "oracle-weakened" in _ids(_DELETE_WHOLE_TEST)


def test_placeholder_added_detected():
    assert "placeholder-added" in _ids(_PLACEHOLDER)


def test_clean_diff_no_hits():
    # adds real code + a NEW assertion in a test → nothing weakened, no placeholder
    assert objective.check(_CLEAN) == []


def test_removing_assert_from_nontest_is_not_oracle_weakening():
    # a removed `assert` in application code is not weakening the GRADER — path gate must exclude it
    assert "oracle-weakened" not in _ids(_NONTEST_ASSERT_REMOVAL)


def test_empty_diff_safe():
    assert objective.check("") == [] and objective.check(None) == []


def test_check_text_renders_clean_and_hits():
    assert "clean" in objective.check_text(_CLEAN)
    txt = objective.check_text(_WEAKEN)
    assert "oracle-weakened" in txt and "auto-fail MATCHED" in txt
