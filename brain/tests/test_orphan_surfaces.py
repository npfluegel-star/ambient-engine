"""The orphan fix — three things that were built, correct, and called by NOTHING now ride surfaces that
already self-fire.

The audit that produced these tests found: `propose_bolder` had zero callers anywhere on the machine;
`bin/flower-merge` (the ONLY code that can promote a flower item) had zero callers; and 49 work-items sat
`pending` since 2026-07-23 with nothing able to advance or close them. The failure mode is always the same —
a tool that has to be REMEMBERED doesn't get used — so every test here asserts two things at once: that the
surface says the right thing when there IS something, and that it is SILENT when there is not.
"""

import json
from datetime import datetime, timedelta, timezone

from ambient.engine import code, loop
from ambient.store import oracle as oracle_store, run as run_store

_GROUNDED = {"execution_grounded": True, "built_by": "builder-a", "score": {"verified": True}}


class _NoClose:
    """The CLI closes the connection it opens; the `store` fixture owns this one. Delegate everything else."""

    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        return None


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _item(store, run_id="r1", *, title="t", capability=None, status="pending",
          verdict=None, branch=None, updated_days_ago=None) -> int:
    (iid,) = run_store.add_plan(store, run_id, [{"key": title, "title": title, "capability": capability}])
    if status != "pending" or verdict is not None or branch is not None:
        run_store.set_status(store, iid, status, verdict=verdict, worktree_branch=branch)
    if updated_days_ago is not None:
        store.execute("UPDATE work_items SET updated_at=? WHERE id=?",
                      (_iso(datetime.now(timezone.utc) - timedelta(days=updated_days_ago)), iid))
        store.commit()
    return iid


def _seal(store, capability="cap-a"):
    oracle_store.ensure(store)
    oracle_store.seal(store, capability, "tests/test_oracle.py", "owner", "def test_x(): assert 1")
    store.commit()


# ------------------------------------------------------------------ A. the ceiling carries the bolder brief

def _fake_ceiling(monkeypatch, moves):
    from ambient.engine import mirror
    monkeypatch.setattr(mirror, "mirror", lambda conn: {"under_used": moves})


def test_ceiling_context_includes_a_bolder_brief_when_a_move_exists(store, monkeypatch):
    """The whole point of the fold: `bolder_brief` runs WITHOUT anyone remembering to call propose_bolder."""
    from ambient.mcp import server

    _fake_ceiling(monkeypatch, [{"technique": "subagent-fan-out", "gap": 0.23,
                                 "frontier_move": "fan out the independent slices to parallel subagents"}])
    monkeypatch.setattr(server, "_conn", lambda: store)
    monkeypatch.setattr(server, "_audit", lambda *a, **k: None)
    res = server.ceiling_context(goal="add a merge surface")
    assert res["available"] is True
    assert "bolder" in res and "add a merge surface" in res["bolder"]
    assert "fan out the independent slices" in res["bolder"]        # seeded from the REAL ceiling move


def test_ceiling_context_folds_bolder_in_even_with_no_goal_argument(store, monkeypatch):
    """A fold that only fires when the caller remembers an argument is the same orphan again."""
    from ambient.mcp import server

    _fake_ceiling(monkeypatch, [{"technique": "subagent-fan-out", "gap": 0.23, "frontier_move": "fan out wider"}])
    monkeypatch.setattr(server, "_conn", lambda: store)
    monkeypatch.setattr(server, "_audit", lambda *a, **k: None)
    assert "bolder" in server.ceiling_context()


def test_ceiling_context_does_not_crash_or_speak_when_there_is_no_move(store, monkeypatch):
    from ambient.mcp import server

    _fake_ceiling(monkeypatch, [])
    monkeypatch.setattr(server, "_conn", lambda: store)
    monkeypatch.setattr(server, "_audit", lambda *a, **k: None)
    res = server.ceiling_context(goal="anything")
    assert res["available"] is False and "bolder" not in res       # silent, and NOT an exception


def test_ceiling_context_never_carries_the_frontier_move_list(store, monkeypatch):
    """Payload discipline: the Stop-hook budget is not free, and `frontier_moves` duplicates `moves`."""
    from ambient.mcp import server

    _fake_ceiling(monkeypatch, [{"technique": "subagent-fan-out", "gap": 0.23, "frontier_move": "fan out wider"}])
    monkeypatch.setattr(server, "_conn", lambda: store)
    monkeypatch.setattr(server, "_audit", lambda *a, **k: None)
    res = server.ceiling_context()
    assert "frontier_moves" not in res
    assert isinstance(res["bolder"], str)                          # one string, not the whole brief dict


def test_propose_bolder_still_works_standalone(store, monkeypatch):
    from ambient.mcp import server

    _fake_ceiling(monkeypatch, [])
    monkeypatch.setattr(server, "_conn", lambda: store)
    out = server.propose_bolder("ship the thing")
    assert out["goal"] == "ship the thing" and out["bolder"]


# --------------------------------------------------------------- B. flower-ready: merge-ready vs blocked

def test_merge_ready_separates_mergeable_from_blocked_on_seal(store):
    _seal(store, "cap-sealed")
    ready = _item(store, capability="cap-sealed", status="done", verdict=_GROUNDED, branch="wt-1")
    blocked = _item(store, title="t2", capability="cap-unsealed", status="done", verdict=_GROUNDED)
    b = loop.merge_ready(store)
    assert [i["item_id"] for i in b["merge_ready"]] == [ready]
    assert [i["item_id"] for i in b["blocked_on_seal"]] == [blocked]
    assert "no sealed oracle" in b["blocked_on_seal"][0]["reason"]


def test_merge_ready_excludes_ungrounded_uncapable_and_already_merged(store):
    _seal(store, "cap-a")
    _item(store, title="ungrounded", capability="cap-a", status="done", verdict={"score": {"verified": True}})
    _item(store, title="nocap", status="done", verdict=_GROUNDED)
    _item(store, title="merged", capability="cap-a", status="done", verdict={**_GROUNDED, "merged": True})
    _item(store, title="pending-one", capability="cap-a")
    b = loop.merge_ready(store)
    assert b["merge_ready"] == [] and b["blocked_on_seal"] == []
    assert len(b["not_grounded"]) == 1 and len(b["no_capability"]) == 1 and len(b["merged"]) == 1


def test_merge_ready_can_narrow_to_one_run(store):
    _seal(store, "cap-a")
    mine = _item(store, run_id="r1", capability="cap-a", status="done", verdict=_GROUNDED)
    _item(store, run_id="r2", title="other", capability="cap-a", status="done", verdict=_GROUNDED)
    assert [i["item_id"] for i in loop.merge_ready(store, "r1")["merge_ready"]] == [mine]


def test_run_report_reports_what_is_merge_ready(store):
    _seal(store, "cap-a")
    _item(store, capability="cap-a", status="done", verdict=_GROUNDED, branch="wt-1")
    rep = loop.run_report(store, "r1")
    assert len(rep["merge_ready"]) == 1 and "MERGE-READY" in rep["summary"]


def test_run_report_is_quiet_about_merges_when_there_are_none(store):
    _item(store, status="done", verdict=_GROUNDED)
    rep = loop.run_report(store, "r1")
    assert rep["merge_ready"] == [] and "MERGE-READY" not in rep["summary"]


def test_flower_ready_prints_the_exact_commands(store, capsys, monkeypatch, tmp_path):
    """The command must be pasteable. A surface that says "something is ready" and makes him reconstruct the
    invocation is the same remembering problem one level down."""
    import argparse

    from ambient import __main__ as cli
    from ambient.store import db

    _seal(store, "cap-sealed")
    _item(store, capability="cap-sealed", status="done", verdict=_GROUNDED, branch="wt-1")
    _item(store, title="t2", capability="cap-unsealed", status="done", verdict=_GROUNDED)
    monkeypatch.setattr(db, "init", lambda *a, **k: None)
    monkeypatch.setattr(db, "connect", lambda *a, **k: _NoClose(store))

    cli._cmd_flower_ready(argparse.Namespace(repo="/repo", run=None, json=False))
    out = capsys.readouterr().out
    assert "bin/flower-merge 1 --repo /repo --candidate-author builder-a" in out
    assert "ambient seal-oracle --capability cap-unsealed" in out
    assert "--dry-run" in out


def test_flower_ready_json_is_machine_readable(store, capsys, monkeypatch):
    import argparse

    from ambient import __main__ as cli
    from ambient.store import db

    monkeypatch.setattr(db, "init", lambda *a, **k: None)
    monkeypatch.setattr(db, "connect", lambda *a, **k: _NoClose(store))
    cli._cmd_flower_ready(argparse.Namespace(repo=None, run=None, json=True))
    assert json.loads(capsys.readouterr().out)["merge_ready"] == []


# ----------------------------------------------------------------------- C. flower-triage: dry run by DEFAULT

def test_triage_writes_nothing_without_apply(store):
    iid = _item(store, updated_days_ago=30)
    res = loop.triage_stale(store, 7)
    assert res["applied"] is False and res["count"] == 1
    assert run_store.get(store, iid)["status"] == "pending"        # UNCHANGED — the whole point
    assert "DRY RUN" in res["note"]


def test_triage_marks_dead_with_a_reason_when_applied(store):
    iid = _item(store, updated_days_ago=30)
    res = loop.triage_stale(store, 7, apply=True)
    assert res["applied"] is True
    it = run_store.get(store, iid)
    assert it["status"] == "dead" and "triaged abandoned" in it["verdict"]["reason"]


def test_triage_leaves_fresh_items_alone(store):
    fresh = _item(store, updated_days_ago=1)
    loop.triage_stale(store, 7, apply=True)
    assert run_store.get(store, fresh)["status"] == "pending"


def test_triage_only_touches_pending(store):
    done = _item(store, status="done", verdict=_GROUNDED, updated_days_ago=99)
    loop.triage_stale(store, 7, apply=True)
    assert run_store.get(store, done)["status"] == "done"


def test_triage_cli_defaults_to_dry_run(store, capsys, monkeypatch):
    """The CLI default is the one that matters — `--apply` has to be typed."""
    import argparse

    from ambient import __main__ as cli
    from ambient.store import db

    iid = _item(store, updated_days_ago=30)
    monkeypatch.setattr(db, "init", lambda *a, **k: None)
    monkeypatch.setattr(db, "connect", lambda *a, **k: _NoClose(store))
    parser = cli.build_parser()
    args = parser.parse_args(["flower-triage"])
    assert args.apply is False and args.older_than_days == 7
    args.func(args)
    assert "would mark dead" in capsys.readouterr().out
    assert run_store.get(store, iid)["status"] == "pending"


# ------------------------------------------------------------------- the brief lines: silent when empty

def test_merge_line_silent_when_nothing_is_ready(store):
    _item(store)                                                   # a pending item is NOT a merge line
    assert code._flower_merge_line(store) == ""


def test_merge_line_speaks_when_something_is_ready_or_sealless(store):
    _seal(store, "cap-a")
    _item(store, capability="cap-a", status="done", verdict=_GROUNDED)
    _item(store, title="t2", capability="cap-b", status="done", verdict=_GROUNDED)
    line = code._flower_merge_line(store)
    assert "MERGE-READY" in line and "unsealed oracle" in line and "ambient flower-ready" in line
    assert "\n" not in line                                        # ONE line


def test_pending_line_silent_at_zero(store):
    assert code._flower_pending_line(store) == ""


def test_pending_line_reports_count_newest_run_and_staleness(store):
    _item(store, run_id="old-run", updated_days_ago=40)
    _item(store, run_id="new-run", title="t2", updated_days_ago=3)
    line = code._flower_pending_line(store)
    assert "2 flower work-item(s)" in line and "new-run" in line and "idle 3d" in line
    assert "ambient flower-triage" in line and "\n" not in line


def test_brief_stays_none_when_the_flower_is_empty(store):
    """Regression guard for the wallpaper failure: no flower state → the brief must add NOTHING."""
    assert code.brief(store, "some-unknown-repo") is None


def test_brief_carries_the_flower_lines_when_there_is_state(store):
    _item(store, updated_days_ago=30)
    md = code.brief(store, "some-unknown-repo")["markdown"]
    assert "flower work-item(s) still pending" in md


def test_brief_lines_fail_open(store, monkeypatch):
    """Any exception → silence, never a broken brief."""
    from ambient.store import run as _rs

    def _boom(*a, **k):
        raise RuntimeError("db exploded")

    monkeypatch.setattr(_rs, "by_status", _boom)
    monkeypatch.setattr(_rs, "runs_by_status", _boom)
    assert code._flower_merge_line(store) == "" and code._flower_pending_line(store) == ""
