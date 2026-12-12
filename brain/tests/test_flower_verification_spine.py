"""The flower's VERIFICATION SPINE — the wiring that turns 'a merge happens only on promote_gate.admit' from
prose into code. Negative tests FIRST (this is a security gate): prove it REFUSES before proving it admits.

Covers, in order:
  1. admit refuses when nothing is sealed
  2. admit refuses a tampered (re-hashed) oracle
  3. admit refuses a self-authored oracle (no provenance separation)
  4. the ADVANCE path refuses a green-looking candidate whose transcript does not corroborate the run
  5. bin/flower-merge refuses on every one of the above — and CANNOT target main even when asked
  6. only then: the whole spine admits + merges a correctly sealed/hashed/separated/corroborated candidate
"""

import json
import pathlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ambient.engine import flower, loop as loop_engine, promote_gate as pg
from ambient.store import oracle as oracle_store, petal_pool, run as run_store

REPO = Path(__file__).resolve().parents[2]
FLOWER_MERGE = REPO / "bin" / "flower-merge"

ORACLE = "def test_acceptance():\n    assert real_behavior_holds()\n"
_PASS = {"passed": True, "stages": {"tests": "pass"}}
_CRIT = {"verdict": "pass", "confidence": 0.9}


# ---------------------------------------------------------------- fixtures


def _transcript(tmp_path, name="run.jsonl", passed=True, ran=True):
    """A Claude Code session JSONL that really does (or doesn't) show a green pytest run."""
    p = tmp_path / name
    if not ran:
        p.write_text(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "echo hello"}}]}}) + "\n")
        return str(p)
    out = "5 passed in 0.3s" if passed else "2 failed, 3 passed"
    p.write_text("\n".join([
        json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "python -m pytest -q"}}]}}),
        json.dumps({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "b1", "content": out, "is_error": not passed}]}}),
    ]) + "\n")
    return str(p)


def _git(repo, *args, check=True):
    return subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=check)


@pytest.fixture()
def gitrepo(tmp_path):
    """A throwaway git repo with a `main` branch, an oracle file, and a candidate feature branch."""
    r = tmp_path / "throwaway"
    (r / "tests").mkdir(parents=True)
    _git(r.parent, "init", "-q", "-b", "main", str(r))
    (r / "tests" / "test_acceptance.py").write_text(ORACLE)
    (r / "README.md").write_text("base\n")
    _git(r, "add", "-A")
    _git(r, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    _git(r, "checkout", "-q", "-b", "cand/item-1")
    (r / "feature.py").write_text("VALUE = 1\n")
    _git(r, "add", "-A")
    _git(r, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "candidate work")
    _git(r, "checkout", "-q", "main")
    return r


def _seal(store, cap="flower_spine", author="owner", content=ORACLE, ref="tests/test_acceptance.py"):
    oracle_store.seal(store, cap, ref, author, content)
    store.commit()


def _item(store, tmp_path, *, capability="flower_spine", transcript=None, claimed=None,
          branch="cand/item-1", built_by="builder", scored_by="scorer"):
    """Create a run + one work-item and drive it through the flower advance path. Returns the item id."""
    ids = run_store.add_plan(store, "spine-run", [{"key": "a", "title": "do the thing",
                                                   "capability": capability}])
    petal_pool.deposit(store, "spine-run", "candidate", {
        "item_id": ids[0], "cascade_result": _PASS, "critic_verdict": _CRIT,
        "built_by": built_by, "scored_by": scored_by, "worktree_branch": branch,
        "transcript_path": transcript, "claimed": claimed})
    tick = flower.select_tick(store, "spine-run", iteration=1)
    return ids[0], tick


def _run_merge(store_conn, tmp_path, item_id, repo, *extra):
    env = dict(os.environ, AMBIENT_DATA_DIR=str(tmp_path), PYTHONPATH=str(REPO / "brain"))
    store_conn.commit()
    return subprocess.run([sys.executable, str(FLOWER_MERGE), str(item_id), "--repo", str(repo),
                           "--db", str(tmp_path / "ambient.sqlite"), *extra],
                          capture_output=True, text=True, env=env)


# ------------------------------------------------------- 1-3: the gate refuses


def test_1_admit_refuses_when_nothing_is_sealed(store):
    r = pg.admit(store, "flower_spine", candidate_author="builder", oracle_content_now=ORACLE)
    assert r["admit"] is False
    assert "no ground-truth oracle sealed" in r["reasons"][0]


def test_2_admit_refuses_a_tampered_oracle(store):
    _seal(store)
    r = pg.admit(store, "flower_spine", candidate_author="builder",
                 oracle_content_now="def test_acceptance():\n    assert True  # gutted\n")
    assert r["admit"] is False
    assert any("changed since it was sealed" in x for x in r["reasons"])


def test_3_admit_refuses_a_self_authored_oracle(store):
    _seal(store, author="builder")
    r = pg.admit(store, "flower_spine", candidate_author="Builder", oracle_content_now=ORACLE)
    assert r["admit"] is False
    assert any("candidate itself" in x for x in r["reasons"])


# ------------------------------------- 4: the advance path binds the transcript


def test_4_advance_refuses_a_fabricated_green_dict(store, tmp_path):
    """THE hole this whole task exists to close: a session deposits a hand-written green cascade dict with a
    transcript that shows no test run at all. The item must NOT go done."""
    t = _transcript(tmp_path, "noruns.jsonl", ran=False)
    iid, tick = _item(store, tmp_path, transcript=t, claimed={"tests_run": True})
    assert run_store.get(store, iid)["status"] != "done"
    assert "not execution-grounded" in tick["advanced"][0]["reason"]


def test_4b_advance_refuses_a_failing_transcript(store, tmp_path):
    t = _transcript(tmp_path, "red.jsonl", passed=False)
    iid, _ = _item(store, tmp_path, transcript=t, claimed={"tests_run": True})
    assert run_store.get(store, iid)["status"] != "done"


def test_4c_advance_refuses_a_missing_transcript(store, tmp_path):
    """No transcript at all = no evidence. The flower path is fail-closed: silence is not corroboration."""
    iid, tick = _item(store, tmp_path, transcript=None, claimed=None)
    assert run_store.get(store, iid)["status"] != "done"
    assert "not execution-grounded" in tick["advanced"][0]["reason"]


def test_4d_advance_refuses_a_vacuous_claim(store, tmp_path):
    """A green transcript but a claim that asserts nothing corroborates VACUOUSLY — must still refuse."""
    t = _transcript(tmp_path, "green.jsonl")
    iid, _ = _item(store, tmp_path, transcript=t, claimed={})
    assert run_store.get(store, iid)["status"] != "done"


def test_4e_advance_records_grounding_and_branch_when_corroborated(store, tmp_path):
    t = _transcript(tmp_path, "green.jsonl")
    iid, _ = _item(store, tmp_path, transcript=t, claimed={"tests_run": True})
    it = run_store.get(store, iid)
    assert it["status"] == "done"
    assert it["verdict"]["execution_grounded"] is True
    assert it["worktree_branch"] == "cand/item-1"          # advance_item now passes the branch through
    assert it["capability"] == "flower_spine"


def test_4f_self_scored_still_fails_even_with_a_real_transcript(store, tmp_path):
    t = _transcript(tmp_path, "green.jsonl")
    iid, _ = _item(store, tmp_path, transcript=t, claimed={"tests_run": True},
                   built_by="same", scored_by="same")
    assert run_store.get(store, iid)["status"] != "done"


# ----------------------------------------- 5: flower-merge refuses everything


def _done_item(store, tmp_path, **kw):
    t = _transcript(tmp_path, "green.jsonl")
    iid, _ = _item(store, tmp_path, transcript=t, claimed={"tests_run": True}, **kw)
    assert run_store.get(store, iid)["status"] == "done"
    return iid


def test_5a_merge_refuses_when_no_oracle_is_sealed(store, tmp_path, gitrepo):
    iid = _done_item(store, tmp_path)
    r = _run_merge(store, tmp_path, iid, gitrepo)
    assert r.returncode != 0
    assert "no ground-truth oracle sealed" in (r.stdout + r.stderr)
    assert _git(gitrepo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == "main"


def test_5b_merge_refuses_a_tampered_oracle(store, tmp_path, gitrepo):
    _seal(store)
    iid = _done_item(store, tmp_path)
    (gitrepo / "tests" / "test_acceptance.py").write_text("def test_acceptance():\n    assert True\n")
    _git(gitrepo, "add", "-A")
    _git(gitrepo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "weaken the oracle")
    r = _run_merge(store, tmp_path, iid, gitrepo)
    assert r.returncode != 0
    assert "changed since it was sealed" in (r.stdout + r.stderr)


def test_5c_merge_refuses_a_self_authored_oracle(store, tmp_path, gitrepo):
    _seal(store, author="builder")
    iid = _done_item(store, tmp_path)
    r = _run_merge(store, tmp_path, iid, gitrepo)
    assert r.returncode != 0
    assert "candidate itself" in (r.stdout + r.stderr)


def test_5d_merge_refuses_an_ungrounded_item(store, tmp_path, gitrepo):
    """An item forced to `done` WITHOUT execution grounding can never be merged."""
    _seal(store)
    ids = run_store.add_plan(store, "spine-run", [{"key": "a", "title": "t", "capability": "flower_spine"}])
    run_store.set_status(store, ids[0], "done", verdict={"score": {"verified": True}},
                         worktree_branch="cand/item-1")
    r = _run_merge(store, tmp_path, ids[0], gitrepo)
    assert r.returncode != 0
    assert "not execution-grounded" in (r.stdout + r.stderr)


def test_5e_merge_refuses_a_missing_branch(store, tmp_path, gitrepo):
    _seal(store)
    iid = _done_item(store, tmp_path, branch="cand/does-not-exist")
    r = _run_merge(store, tmp_path, iid, gitrepo)
    assert r.returncode != 0
    assert "branch" in (r.stdout + r.stderr).lower()


def test_5f_merge_refuses_a_dirty_tree(store, tmp_path, gitrepo):
    _seal(store)
    iid = _done_item(store, tmp_path)
    (gitrepo / "dirty.txt").write_text("uncommitted\n")
    r = _run_merge(store, tmp_path, iid, gitrepo)
    assert r.returncode != 0
    assert "dirty" in (r.stdout + r.stderr).lower()


@pytest.mark.parametrize("asked", ["main", "master", "refs/heads/main", "HEAD", "../main",
                                   "flower/../main", "flower/"])
def test_5g_merge_cannot_target_main_even_if_asked(store, tmp_path, gitrepo, asked):
    """Structural, not disinclined: any target outside the flower/ namespace is refused before git runs."""
    _seal(store)
    iid = _done_item(store, tmp_path)
    r = _run_merge(store, tmp_path, iid, gitrepo, "--integration-branch", asked)
    assert r.returncode != 0
    assert "flower/" in (r.stdout + r.stderr)
    head = _git(gitrepo, "rev-parse", "main").stdout.strip()
    assert head == _git(gitrepo, "rev-parse", "main").stdout.strip()
    assert "feature.py" not in _git(gitrepo, "ls-tree", "--name-only", "main").stdout


def test_5h_merge_never_pushes():
    """The script must contain no push/remote-write verb at all — deploy is never the agent's."""
    src = FLOWER_MERGE.read_text()
    for forbidden in ('"push"', "'push'", "git push", '"remote"'):
        assert forbidden not in src


def test_5i_merge_refuses_an_item_with_no_capability(store, tmp_path, gitrepo):
    _seal(store)
    iid = _done_item(store, tmp_path, capability=None)
    r = _run_merge(store, tmp_path, iid, gitrepo)
    assert r.returncode != 0
    assert "capability" in (r.stdout + r.stderr).lower()


# --------------------------------------------- 6: and only now, the happy path


def test_6_merge_admits_a_fully_verified_candidate(store, tmp_path, gitrepo):
    _seal(store)
    iid = _done_item(store, tmp_path)
    r = _run_merge(store, tmp_path, iid, gitrepo)
    assert r.returncode == 0, r.stdout + r.stderr
    out = json.loads(r.stdout)
    assert out["merged"] is True and out["target"] == "flower/integration"

    # merged onto the integration branch...
    assert "feature.py" in _git(gitrepo, "ls-tree", "--name-only", "flower/integration").stdout
    # ...and main is untouched.
    assert "feature.py" not in _git(gitrepo, "ls-tree", "--name-only", "main").stdout

    # and the verdict now carries `merged` — the field run_report has always read and never seen written.
    it = run_store.get(store, iid)
    assert it["verdict"]["merged"] is True
    rep = loop_engine.run_report(store, "spine-run")
    assert [m["id"] for m in rep["merged_to_main"]] == [iid]


def test_6b_merge_is_idempotent(store, tmp_path, gitrepo):
    _seal(store)
    iid = _done_item(store, tmp_path)
    assert _run_merge(store, tmp_path, iid, gitrepo).returncode == 0
    second = _run_merge(store, tmp_path, iid, gitrepo)
    assert second.returncode == 0
    assert json.loads(second.stdout).get("already_merged") is True


# ------------------------------------------------- structural property guards


def test_flower_engine_stays_filesystem_and_subprocess_free():
    src = (REPO / "brain" / "ambient" / "engine" / "flower.py").read_text()
    for forbidden in ("import os", "import subprocess", "from pathlib", "Path(", "open("):
        assert forbidden not in src, f"flower.py must stay filesystem-free — found {forbidden!r}"


# ------------------------------------------------- the seal ritual + the trusted reader


def test_seal_oracle_cli_creates_the_table_and_pins_the_hash(tmp_path, monkeypatch, capsys):
    """`sealed_oracle` has never existed on the live DB, so the gate refused everything. The ritual is what
    makes the gate mean anything — and it must create the table itself."""
    from ambient.__main__ import main as cli
    from ambient.store import db, oracle as oracle_store

    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    src = tmp_path / "oracle.py"
    src.write_text(ORACLE)
    assert cli(["seal-oracle", "--capability", "cap_x", "--oracle-file", str(src), "--author", "owner"]) == 0

    conn = db.connect()
    try:
        rec = oracle_store.get(conn, "cap_x")
    finally:
        conn.close()
    assert rec["author"] == "owner"
    assert rec["content_hash"] == oracle_store.content_hash(ORACLE)


def test_seal_oracle_cli_refuses_an_empty_oracle(tmp_path, monkeypatch):
    from ambient.__main__ import main as cli

    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    empty = tmp_path / "empty.py"
    empty.write_text("   \n")
    assert cli(["seal-oracle", "--capability", "c", "--oracle-file", str(empty)]) == 2


def test_seal_oracle_cli_stores_a_repo_relative_ref(tmp_path, monkeypatch):
    from ambient.__main__ import main as cli
    from ambient.store import db, oracle as oracle_store

    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "o.py").write_text(ORACLE)
    assert cli(["seal-oracle", "--capability", "c", "--oracle-file", str(repo / "tests" / "o.py"),
                "--repo", str(repo), "--author", "owner"]) == 0
    conn = db.connect()
    try:
        assert oracle_store.get(conn, "c")["oracle_ref"] == "tests/o.py"
    finally:
        conn.close()


def test_trusted_reader_is_fail_closed(tmp_path):
    base = tmp_path / "repo"
    (base / "tests").mkdir(parents=True)
    (base / "tests" / "o.py").write_text(ORACLE)

    assert oracle_store.read_ref(None)["ok"] is False
    assert oracle_store.read_ref({"oracle_ref": ""})["ok"] is False
    # a relative ref with no trusted base dir cannot be sourced at all
    assert oracle_store.read_ref({"oracle_ref": "tests/o.py"})["ok"] is False
    # traversal out of the trusted root is refused
    outside = oracle_store.read_ref({"oracle_ref": "../secret.py"}, base_dir=str(base))
    assert outside["ok"] is False and "escapes" in outside["error"]
    # a ref that no longer exists is refused (you cannot prove an absent file is untampered)
    assert oracle_store.read_ref({"oracle_ref": "tests/gone.py"}, base_dir=str(base))["ok"] is False
    # and the honest case reads
    ok = oracle_store.read_ref({"oracle_ref": "tests/o.py"}, base_dir=str(base))
    assert ok["ok"] is True and ok["content"] == ORACLE


def test_capability_column_migrates_onto_a_pre_existing_table(tmp_path):
    """The live DB's work_items predates `capability`. The migration must be additive, not a rebuild."""
    import sqlite3
    conn = sqlite3.connect(str(tmp_path / "legacy.sqlite"))
    conn.executescript("""
        CREATE TABLE work_items (
            id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, title TEXT NOT NULL, detail TEXT,
            deps TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'pending', worktree_branch TEXT,
            verdict TEXT, attempts INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT '2020-01-01', updated_at TEXT NOT NULL DEFAULT '2020-01-01');
        INSERT INTO work_items (run_id, title) VALUES ('old-run', 'legacy item');
    """)
    run_store.ensure(conn)
    old = run_store.items(conn, "old-run")
    assert len(old) == 1 and old[0]["capability"] is None and old[0]["title"] == "legacy item"
    ids = run_store.add_plan(conn, "old-run", [{"key": "n", "title": "new", "capability": "cap_y"}])
    assert run_store.get(conn, ids[0])["capability"] == "cap_y"


def test_verdict_round_trips_as_a_dict(store):
    """Regression: `_load` was list-only, so every verdict silently read back as [] — which is why
    run_report's merged_to_main could never have shown anything even once `merged` was written."""
    ids = run_store.add_plan(store, "r", [{"key": "a", "title": "t"}])
    run_store.set_status(store, ids[0], "done", verdict={"merged": True, "score": {"verified": True}})
    assert run_store.get(store, ids[0])["verdict"] == {"merged": True, "score": {"verified": True}}


def test_mcp_seal_oracle_is_privileged(tmp_path, monkeypatch):
    """`author` is a free string, so an unprivileged seal is a forgery route: a loop seals the oracle IT wrote
    while typing 'user_move' in the author field, and provenance separation waves it through. Default-deny."""
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    from ambient.mcp import server
    from ambient.store import db

    db.init()
    fn = getattr(server.seal_oracle, "fn", server.seal_oracle)
    out = fn(capability="cap_forged", oracle_ref="tests/o.py", author="owner", content=ORACLE,
             authority_token="not-the-token")
    assert out.get("sealed") is None and "authority token" in out["error"]

    conn = db.connect()
    try:
        assert oracle_store.get(conn, "cap_forged") is None      # nothing was written
    finally:
        conn.close()


# --- gap 2: the oracle must be the thing that actually ran -----------------------------------------

def _cmd_transcript(tmp_path, command, result="1 passed", is_error=False):
    tmp_path = pathlib.Path(tmp_path); tmp_path.mkdir(parents=True, exist_ok=True)
    """A minimal CC session JSONL with one Bash test-runner call and its captured result."""
    import json as _j
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join([
        _j.dumps({"message": {"content": [
            {"type": "tool_use", "id": "u1", "name": "Bash", "input": {"command": command}}]}}),
        _j.dumps({"message": {"content": [
            {"type": "tool_result", "tool_use_id": "u1", "is_error": is_error,
             "content": [{"type": "text", "text": result}]}]}}),
    ]))
    return str(p)


def test_grounding_refuses_a_green_run_that_never_touched_the_oracle(tmp_path):
    """THE HOLE. A candidate runs pytest on something trivial, goes green, and would otherwise be
    'execution-grounded' against a sealed oracle that never executed. Fail-closed: the passing test
    command must reference the sealed oracle ref."""
    from ambient.engine import loop
    t = _cmd_transcript(tmp_path, "pytest tests/test_trivial.py")
    r = loop.execution_grounded(t, {"tests_run": True}, oracle_ref="tests/test_the_real_oracle.py")
    assert r["grounded"] is False
    assert "oracle" in r["reason"].lower()


def test_grounding_accepts_a_green_run_that_names_the_oracle(tmp_path):
    from ambient.engine import loop
    t = _cmd_transcript(tmp_path, "uv run pytest tests/test_the_real_oracle.py -q")
    r = loop.execution_grounded(t, {"tests_run": True}, oracle_ref="tests/test_the_real_oracle.py")
    assert r["grounded"] is True


def test_grounding_matches_the_oracle_on_a_path_boundary(tmp_path):
    """'test_oracle.py' must not be satisfied by 'test_oracle_helpers.py'."""
    from ambient.engine import loop
    t = _cmd_transcript(tmp_path, "pytest tests/test_oracle_helpers.py")
    r = loop.execution_grounded(t, {"tests_run": True}, oracle_ref="tests/test_oracle.py")
    assert r["grounded"] is False


def test_grounding_without_an_oracle_ref_is_unchanged(tmp_path):
    """Back-compat: callers that pass no oracle_ref keep the previous behaviour."""
    from ambient.engine import loop
    t = _cmd_transcript(tmp_path, "pytest tests/test_trivial.py")
    assert loop.execution_grounded(t, {"tests_run": True})["grounded"] is True


def test_grounding_refuses_when_the_oracle_ran_but_failed(tmp_path):
    from ambient.engine import loop
    t = _cmd_transcript(tmp_path, "pytest tests/test_oracle.py", result="1 failed", is_error=False)
    r = loop.execution_grounded(t, {"tests_run": True}, oracle_ref="tests/test_oracle.py")
    assert r["grounded"] is False


def test_unfiltered_suite_run_counts_as_running_the_oracle(tmp_path):
    """The one deliberate loosening: `pytest -q` runs everything, so it ran the oracle. Superset
    argument, not a concession — see the narrowed cases below."""
    from ambient.engine import loop
    for cmd in ("python -m pytest -q", "uv run pytest", "npm test", "cargo test"):
        t = _cmd_transcript(tmp_path / cmd.replace(" ", "_").replace("/", "_"), cmd)
        r = loop.execution_grounded(t, {"tests_run": True}, oracle_ref="tests/test_acceptance.py")
        assert r["grounded"] is True, f"{cmd!r} should count as a whole-suite run"


def test_narrowed_runs_must_still_name_the_oracle(tmp_path):
    from ambient.engine import loop
    for cmd in ("pytest -k trivial", "uv run pytest tests/test_trivial.py",
                "pytest --lf", "pytest tests/unit/"):
        d = tmp_path / cmd.replace(" ", "_").replace("/", "_").replace("-", "")
        d.mkdir(parents=True, exist_ok=True)
        t = _cmd_transcript(d, cmd)
        r = loop.execution_grounded(t, {"tests_run": True}, oracle_ref="tests/test_acceptance.py")
        assert r["grounded"] is False, f"{cmd!r} is narrowed and must name the oracle"
