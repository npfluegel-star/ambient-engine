import json
from datetime import datetime, timedelta
from pathlib import Path

from ambient.engine import code, triggers
from ambient.engine.daily_stats import _LOCAL
from ambient.enrich import claude_code
from ambient.store.queries import iso_z, utc_now


def _csess(store, sid, project, started, ended, prompts=1, commands=0, edits=0):
    store.execute(
        "INSERT INTO code_sessions (session_id, project, started_at, ended_at, "
        "prompts, commands, edits) VALUES (?,?,?,?,?,?,?)",
        (sid, project, started, ended, prompts, commands, edits))


def _trigs(store, cids):
    return {store.execute("SELECT trigger FROM catches WHERE catch_id=?",
                          (c,)).fetchone()["trigger"] for c in cids}


def _write_session(d, sid, cwd, branch, prompts, bash=0, edits=0):
    lines = []
    for i, p in enumerate(prompts):
        lines.append({"type": "user", "timestamp": f"2026-06-2{i}T10:00:00Z",
                      "cwd": cwd, "gitBranch": branch,
                      "message": {"role": "user", "content": p}})
    for _ in range(bash):
        lines.append({"type": "assistant", "timestamp": "2026-06-26T10:01:00Z",
                      "cwd": cwd, "message": {"role": "assistant",
                      "content": [{"type": "tool_use", "name": "Bash", "input": {}}]}})
    for _ in range(edits):
        lines.append({"type": "assistant", "timestamp": "2026-06-26T10:02:00Z",
                      "cwd": cwd, "message": {"role": "assistant",
                      "content": [{"type": "tool_use", "name": "Edit", "input": {}}]}})
    (d / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in lines))


def _git_repo(d, *, detach=False):
    import subprocess
    d.mkdir(parents=True, exist_ok=True)
    run = lambda *a: subprocess.run(("git", "-C", str(d), *a), capture_output=True, check=True)
    run("init", "-q", "-b", "real-branch")
    run("config", "user.email", "t@t")
    run("config", "user.name", "t")
    (d / "f").write_text("x")
    run("add", "f")
    run("commit", "-qm", "c")
    if detach:
        sha = subprocess.run(("git", "-C", str(d), "rev-parse", "HEAD"),
                             capture_output=True, text=True, check=True).stdout.strip()
        run("checkout", "-q", sha)
    return d


# --- BUG: the brief reported `branch HEAD` (Claude Code writes that placeholder into SUBAGENT
# transcripts, and ingest stored it verbatim). It must resolve the real branch instead. -------------

def test_resolve_branch_prefers_a_real_stored_name(tmp_path):
    assert code._resolve_branch("fix/stack-repair", str(tmp_path)) == "fix/stack-repair"


def test_resolve_branch_replaces_the_HEAD_placeholder_from_the_working_tree(tmp_path):
    repo = _git_repo(tmp_path / "repo")
    assert code._resolve_branch("HEAD", str(repo)) == "real-branch"
    assert code._resolve_branch(None, str(repo)) == "real-branch"


def test_resolve_branch_reports_a_genuine_detached_head_honestly(tmp_path):
    repo = _git_repo(tmp_path / "detached", detach=True)
    got = code._resolve_branch("HEAD", str(repo))
    assert got is not None and got.startswith("detached at ")
    assert got != "HEAD" and len(got.split("detached at ")[1]) >= 7   # a real short sha, not a placeholder


def test_resolve_branch_degrades_to_none_when_the_tree_is_gone(tmp_path):
    assert code._resolve_branch("HEAD", str(tmp_path / "nope")) is None
    assert code._resolve_branch("HEAD", None) is None
    assert code._resolve_branch("HEAD", str(tmp_path)) is None       # a dir, but not a git repo


def test_ingest_prefers_a_real_branch_over_the_placeholder(store, tmp_path, monkeypatch):
    proj = tmp_path / "-Users-you-ambient"
    proj.mkdir()
    lines = [{"type": "user", "timestamp": "2026-07-29T10:00:00Z", "cwd": "~/ambient",
              "gitBranch": "HEAD", "message": {"role": "user", "content": "first turn"}},
             {"type": "user", "timestamp": "2026-07-29T10:01:00Z", "cwd": "~/ambient",
              "gitBranch": "fix/stack-repair", "message": {"role": "user", "content": "second turn"}}]
    (proj / "mixed.jsonl").write_text("\n".join(json.dumps(x) for x in lines))
    monkeypatch.setattr(claude_code, "PROJECTS", tmp_path)
    claude_code.ingest(store)
    store.commit()
    row = store.execute("SELECT git_branch FROM code_sessions WHERE session_id='mixed'").fetchone()
    assert row["git_branch"] == "fix/stack-repair"   # NOT the "HEAD" placeholder seen first


def test_ingest_parses_and_queries(store, tmp_path, monkeypatch):
    proj = tmp_path / "-Users-you-ambient"
    proj.mkdir()
    _write_session(proj, "sess-1", "~/ambient", "main",
                   ["build the deal radar", "fix the cold_entity test",
                    "<system-reminder>ignore me</system-reminder>"], bash=3, edits=2)
    monkeypatch.setattr(claude_code, "PROJECTS", tmp_path)

    assert claude_code.ingest(store) == 1
    store.commit()
    row = store.execute("SELECT * FROM code_sessions WHERE session_id='sess-1'").fetchone()
    assert row["project"] == "ambient" and row["git_branch"] == "main"
    assert row["commands"] == 3 and row["edits"] == 2
    assert row["prompts"] == 2          # the <system-reminder> is filtered out

    projs = code.projects(store)
    assert projs[0]["project"] == "ambient" and projs[0]["sessions"] == 1
    r = code.resume(store, "ambient")
    assert "fix the cold_entity test" in r["recent_prompts"] and r["branch"] == "main"
    assert code.search_prompts(store, "radar")[0]["text"] == "build the deal radar"

    assert claude_code.ingest(store) == 0   # unchanged file → skipped (incremental)


def test_project_name_uses_git_root(tmp_path):
    repo = tmp_path / "myrepo"
    (repo / ".git").mkdir(parents=True)
    (repo / "src").mkdir()
    assert claude_code._project_name(str(repo / "src")) == "myrepo"   # subdir → repo
    assert claude_code._project_name(str(tmp_path / "loose")) == "loose"  # no repo


# NB: v2 dropped the standalone code_stuck / code_resume / ship_log / project_digest
# catches (build-noise). The Claude-Code parsing + query engine below is unchanged.
def test_brief_composes_and_none_for_unknown(store):
    now = utc_now()
    _csess(store, "old", "ambient", iso_z(now - timedelta(days=3)),
           iso_z(now - timedelta(days=3)), prompts=4, commands=10, edits=8)
    store.execute("INSERT INTO code_prompts (session_id, project, ts, text, edits_after) "
                  "VALUES ('old','ambient',?, 'Build the deal radar in triggers.py', 5)",
                  (iso_z(now - timedelta(days=3)),))
    store.commit()
    b = code.brief(store, "ambient")
    assert b and b["project"] == "ambient"
    assert "ambient" in b["markdown"] and "left off" in b["markdown"].lower()
    assert "1 session" in b["markdown"]                      # velocity line
    assert code.brief(store, "nonexistent-project") is None


def test_find_prior_work_excludes_current_project(store):
    store.execute("INSERT INTO code_prompts (session_id, project, text, edits_after, "
                  "corrected) VALUES ('a','demo-app','wire up the oauth flow with PKCE',6,0)")
    store.execute("INSERT INTO code_prompts (session_id, project, text, edits_after, "
                  "corrected) VALUES ('b','ambient','add oauth to the remote mcp',4,0)")
    store.commit()
    projs = [m["project"] for m in code.find_prior_work(store, "oauth", exclude_project="ambient")]
    assert "demo-app" in projs and "ambient" not in projs


def test_fts_recall_multiterm_out_of_order(store):
    # FTS matches both terms regardless of order — a LIKE '%oauth pkce%' would miss this.
    store.execute("INSERT INTO code_prompts (session_id, project, text, edits_after, "
                  "corrected) VALUES ('a','proj-a','implement PKCE in the oauth flow',5,0)")
    store.execute("INSERT INTO code_prompts (session_id, project, text, edits_after, "
                  "corrected) VALUES ('b','proj-b','unrelated prompt about dashboards',2,0)")
    store.commit()
    texts = [x["text"] for x in code.find_prior_work(store, "oauth pkce")]
    assert any("PKCE" in t for t in texts)
    assert not any("dashboard" in t for t in texts)


def test_fts_query_none_falls_back(store):
    assert code._fts_query("!! ??") is None
    store.execute("INSERT INTO code_prompts (session_id, project, text, edits_after, "
                  "corrected) VALUES ('a','p','anything',1,0)")
    store.commit()
    assert isinstance(code.find_prior_work(store, "!!"), list)   # LIKE fallback, no crash


def test_project_health(store):
    now = utc_now()
    _csess(store, "a", "active-proj", iso_z(now - timedelta(days=1)),
           iso_z(now - timedelta(days=1)), edits=5)
    _csess(store, "b", "stale-proj", iso_z(now - timedelta(days=20)),
           iso_z(now - timedelta(days=20)), edits=5)
    store.commit()
    h = {x["project"]: x["status"] for x in code.project_health(store)}
    assert h["active-proj"] == "active" and h["stale-proj"] == "stalled"
