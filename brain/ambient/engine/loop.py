"""Driver policy for the autonomous loop (Phase 1) — the model-free decision functions the driver SKILL composes.

Like `engine/evolve.py` and `engine/tournament.py`, the brain OWNS the policy and the harness does the dispatch: this
module never calls a model, spawns a builder, or writes a file. It answers two questions for the in-session driver:
  1. `next_step(run_id)` — given the run's state + budget + health, what should the driver DO right now?
     (halt | done | escalate | wait | dispatch-this-ready-wave). The Phase-0 breakers are checked FIRST, every step.
  2. `advance_item(item_id, evidence)` — given a built+verified candidate's evidence, what status does the item take?
     (done | pending-retry | dead | escalated). Verification = `tournament.score` (cascade AND affirmative critic);
     a checkpoint ESCALATE overrides everything (a meaningful branch never auto-completes).

Composes: store/run (state), engine/budget + engine/loop_health (the hard breakers), engine/tournament.score (verify).
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from ambient.engine import budget, jsonl_verify, loop_health, tournament
from ambient.store import run as run_store

DEFAULT_MAX_ATTEMPTS = 3     # per work-item, before it's declared dead (complements the loop-wide thrash guard)


def next_step(conn: sqlite3.Connection, run_id: str, *, iteration: int,
              recent_failed_attempts: list[str] | None = None) -> dict[str, Any]:
    """The master per-tick decision. Order matters: the HARD breakers (budget, then health) are checked BEFORE any
    dispatch, so a run over budget or thrashing HALTS even if work is 'ready'. Returns {action, reason, ...}."""
    b = budget.budget_exhausted(conn, run_id)
    if b["exhausted"]:
        return {"action": "halt", "reason": "budget exhausted — " + "; ".join(b["breaches"]), "budget": b}

    h = loop_health.should_halt(iteration, recent_failed_attempts or [])
    if h["halt"]:
        return {"action": "halt", "reason": "loop health — " + str(h["reason"])}

    prog = run_store.progress(conn, run_id)
    if prog["complete"]:
        return {"action": "done", "reason": "all work-items terminal", "progress": prog}

    ready = run_store.ready_set(conn, run_id)
    if ready:
        return {"action": "dispatch", "reason": f"{len(ready)} runnable work-item(s)", "ready": ready,
                "progress": prog, "budget": b}

    # nothing runnable and not complete: either work is in flight (wait) or the frontier is blocked on escalations
    if prog["in_flight"] > 0:
        return {"action": "wait", "reason": "work in flight; nothing new runnable", "progress": prog}
    escalated = [it for it in run_store.items(conn, run_id) if it["status"] == "escalated"]
    return {"action": "escalate", "reason": "no runnable items — frontier blocked on escalations/dead items",
            "escalations": escalated, "blocked": run_store.blocked_by_escalation(conn, run_id), "progress": prog}


def run_report(conn: sqlite3.Connection, run_id: str) -> dict[str, Any]:
    """The ONE batched surface for the user (Phase 3 — the ~2-touchpoint model + anti-silent-failure discipline). Instead
    of nagging per-item, the driver resolves clear/reframe itself and surfaces this at a halt/escalate/done: what got
    DONE (and merged vs. left on a branch), what ESCALATED (meaningful branches, batched), what DIED (gave up, with
    reasons), what's BLOCKED behind an escalation, the budget spend, and an honest completeness flag. `needs_human` is
    True whenever anything did not cleanly finish — the report never reads green while work is unresolved."""
    prog = run_store.progress(conn, run_id)
    its = run_store.items(conn, run_id)
    b = budget.budget_exhausted(conn, run_id)

    def _f(status: str) -> list[dict]:
        return [{"id": it["id"], "title": it["title"], "branch": it["worktree_branch"], "verdict": it["verdict"]}
                for it in its if it["status"] == status]

    escalated, dead = _f("escalated"), _f("dead")
    # `merged` is written by bin/flower-merge, and ONLY after promote_gate.admit — and it means merged to the
    # flower/ INTEGRATION branch, never to main. Merging to main stays a human act; the key keeps its historical
    # name (`merged_to_main`) so existing readers don't break, but the summary says what actually happened.
    merged = [d for d in _f("done") if isinstance(d.get("verdict"), dict) and d["verdict"].get("merged")]
    # What is one command away, and what is stuck behind a MISSING SEAL — reported at the flower's close, which
    # is the moment it's actionable. Without this the report said "3 done" and never said "and 3 of them can be
    # promoted right now" or "and none of them can, because nothing was ever sealed".
    try:
        mr = merge_ready(conn, run_id)
    except Exception:      # noqa: BLE001 — the report must never fail on its newest section
        mr = {"merge_ready": [], "blocked_on_seal": []}
    return {
        "run_id": run_id, "complete": prog["complete"],
        "summary": (f"{prog['done']}/{prog['total']} done ({len(merged)} merged to the flower/ integration "
                    f"branch — main is still a human act), "
                    f"{len(escalated)} escalated, {len(dead)} dead, {prog['in_flight']} in flight"
                    + (f" · {len(mr.get('merge_ready', []))} MERGE-READY (bin/flower-merge)"
                       if mr.get("merge_ready") else "")
                    + (f" · {len(mr.get('blocked_on_seal', []))} blocked on a sealed oracle "
                       "(ambient seal-oracle)" if mr.get("blocked_on_seal") else "")),
        "done": _f("done"), "merged_to_main": merged, "merged": merged,
        "merge_ready": mr.get("merge_ready", []), "blocked_on_seal": mr.get("blocked_on_seal", []),
        "escalated": escalated, "dead": dead,
        "blocked": run_store.blocked_by_escalation(conn, run_id),
        "in_flight": _f("building") + _f("verifying"),
        "budget": {"spend": b.get("spend"), "exhausted": b.get("exhausted"), "breaches": b.get("breaches")},
        # honest: needs a human whenever ANYTHING is unresolved (escalated / dead / blocked / over budget / in flight)
        "needs_human": bool(escalated or dead or run_store.blocked_by_escalation(conn, run_id)
                            or b.get("exhausted") or prog["in_flight"] or not prog["complete"]),
    }


# ------------------------------------------------------------------------------- what is actually mergeable
#
# `bin/flower-merge` is the only code that can promote a flower item, and until now nothing on the machine
# named it — so an item could sit `done` forever with no one able to see that it was one command away (or,
# more often, one SEAL away). These two functions are the read side of that: model-free, no git, no files.


def _sealed_oracles(conn: sqlite3.Connection) -> dict[str, str]:
    """{capability: oracle_ref} for everything sealed — ONE query, because this read runs on the SessionStart
    path and a per-item lookup would re-`ensure` the table once per done item."""
    try:
        from ambient.store import oracle as oracle_store
        oracle_store.ensure(conn)
        return {r[0]: r[1] for r in conn.execute("SELECT capability, oracle_ref FROM sealed_oracle")}
    except Exception:      # noqa: BLE001 — an unreadable registry reads as "nothing sealed" (fail-closed)
        return {}


def _merge_readiness(conn: sqlite3.Connection, item: dict, sealed: dict[str, str]) -> dict[str, Any]:
    """Classify ONE done item: is it merge-ready, blocked on a seal, or not a merge candidate at all?

    Mirrors `bin/flower-merge._gate`'s cheap structural refusals in the same order — capability, then
    execution-grounding, then a sealed oracle — deliberately WITHOUT re-deriving them: this is a read that
    predicts the gate's answer, never a second gate. The merge itself still runs every check for real.
    """
    verdict = item["verdict"] if isinstance(item["verdict"], dict) else {}
    capability = (item.get("capability") or "").strip()
    grounded = verdict.get("execution_grounded") is True
    base = {"item_id": item["id"], "run_id": item["run_id"], "title": item["title"],
            "capability": capability or None, "branch": item.get("worktree_branch"),
            "built_by": verdict.get("built_by"), "merged": bool(verdict.get("merged"))}
    if base["merged"]:
        return {**base, "state": "merged", "reason": f"already merged into {verdict.get('merged_into')}"}
    if not capability:
        return {**base, "state": "no_capability",
                "reason": "no `capability` — nothing to judge it against; it can never merge (set it at "
                          "item creation)"}
    if not grounded:
        return {**base, "state": "not_grounded",
                "reason": "verdict is not execution_grounded — its green cascade is self-report only"}
    if capability not in sealed:
        return {**base, "state": "blocked_on_seal", "oracle_ref": None,
                "reason": f"no sealed oracle for capability {capability!r} — the promote gate refuses "
                          "everything for an unsealed capability, so THIS is the blocker"}
    return {**base, "state": "merge_ready", "oracle_ref": sealed[capability],
            "reason": f"done, execution-grounded, and {capability!r} has a sealed oracle — one merge command away"}


def merge_ready(conn: sqlite3.Connection, run_id: str | None = None) -> dict[str, Any]:
    """The merge surface: every `done` item (across runs, or one run) bucketed by what stands between it and
    `bin/flower-merge`. Returns {merge_ready, blocked_on_seal, not_grounded, no_capability, merged}."""
    from ambient.store import run as _run_store
    out: dict[str, list[dict]] = {"merge_ready": [], "blocked_on_seal": [], "not_grounded": [],
                                  "no_capability": [], "merged": []}
    sealed = _sealed_oracles(conn)
    for item in _run_store.by_status(conn, "done", run_id=run_id):
        r = _merge_readiness(conn, item, sealed)
        out[r["state"]].append(r)
    return out


#: How long a `pending` work-item may sit untouched before triage will call it abandoned.
DEFAULT_STALE_DAYS = 7


def stale_pending(conn: sqlite3.Connection, older_than_days: int = DEFAULT_STALE_DAYS,
                  *, run_id: str | None = None, now: str | None = None) -> list[dict[str, Any]]:
    """Pending items untouched for `older_than_days` — the ones whose session simply ended. Read-only."""
    from datetime import datetime, timedelta, timezone
    ref = datetime.now(timezone.utc) if now is None else datetime.fromisoformat(now.replace("Z", "+00:00"))
    cutoff = ref - timedelta(days=max(0, int(older_than_days)))
    from ambient.store import run as _run_store
    out = []
    for it in _run_store.by_status(conn, "pending", run_id=run_id):
        ts = (it.get("updated_at") or it.get("created_at") or "")
        try:
            when = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            continue                        # an unparseable timestamp is NOT evidence of abandonment
        if when <= cutoff:
            out.append({"item_id": it["id"], "run_id": it["run_id"], "title": it["title"],
                        "updated_at": it["updated_at"], "idle_days": max(0, (ref - when).days)})
    return out


def triage_stale(conn: sqlite3.Connection, older_than_days: int = DEFAULT_STALE_DAYS, *,
                 apply: bool = False, run_id: str | None = None) -> dict[str, Any]:
    """Mark abandoned pending items `dead`, with a reason. DRY RUN unless `apply=True` — the default writes
    NOTHING, because a bulk status write over work the user may still want is exactly the kind of act that should
    require a second, deliberate keystroke."""
    stale = stale_pending(conn, older_than_days, run_id=run_id)
    if apply:
        from ambient.store import run as _run_store
        for s in stale:
            _run_store.set_status(conn, s["item_id"], "dead",
                                  verdict={"reason": f"triaged abandoned — pending and untouched for "
                                                     f"{s['idle_days']}d (>= {older_than_days}d)",
                                           "triaged": True, "prior_status": "pending"})
    return {"applied": bool(apply), "older_than_days": older_than_days, "count": len(stale), "items": stale,
            "note": ("marked dead" if apply else "DRY RUN — nothing was written; re-run with --apply to mark "
                     "these dead")}


def _independently_scored(built_by: str | None, scored_by: str | None) -> bool:
    """Separation of duty, MECHANIZED (audit: this was prose-only in the skill). A build counts as independently
    verified only if BOTH the builder and scorer are NAMED and DIFFERENT — a self-scored candidate (or one with
    unknown provenance) is NOT verified, no matter how green its cascade+critic dicts look. Mirrors the same guard in
    store/tournament.record_candidate so the loop's own advance path can't bypass it."""
    bb, sb = (built_by or "").strip().lower(), (scored_by or "").strip().lower()
    return bool(bb) and bool(sb) and bb != sb


#: A test-selection filter. Any of these means the run was NARROWED, so it is not safe to assume the
#: oracle was among what executed.
_TEST_FILTER = re.compile(r"(^|\s)(-k|-m|--deselect|--last-failed|--lf|--failed-first|--ff)(\s|=|$)")
#: A bare path argument to the runner (`pytest tests/foo.py`, `pytest tests/`) — also a narrowing.
_PATH_ARG = re.compile(r"(^|\s)[\w./-]+/[\w./-]*|\s[\w-]+\.(py|js|ts|rb|go)(\s|$)")


def _is_unfiltered_suite_run(command: str) -> bool:
    """Is this a whole-suite run — i.e. one that provably includes every test, oracle included?

    `pytest -q` or `npm test` runs everything, so it runs the sealed oracle too; demanding that such a
    command *name* the oracle would refuse the most common legitimate evidence there is. A run that
    selects (`-k`, `--lf`) or takes a path argument is narrowed, and must name the oracle explicitly.
    """
    c = (command or "").strip()
    if not c:
        return False
    # Strip the runner invocation FIRST, then inspect what's left. Order matters: the `-m` in
    # `python -m pytest` is Python's module flag, and checking for filters before stripping would read it
    # as pytest's marker filter and refuse the single most common way to run a suite.
    tail = re.sub(r"^(uv\s+run\s+|poetry\s+run\s+|npx\s+|python[0-9.]*\s+-m\s+)?"
                  r"(pytest|unittest|nose2|jest|vitest|npm\s+test|yarn\s+test|go\s+test|cargo\s+test)\b",
                  "", c, count=1).strip()
    if tail == c:                      # nothing was stripped → not a runner we recognise
        return False
    if _TEST_FILTER.search(" " + tail):
        return False
    return not _PATH_ARG.search(" " + tail)


def _names_oracle(command: str, oracle_ref: str) -> bool:
    """Does this shell command actually invoke the sealed oracle?

    Path-boundary match, mirroring `jsonl_verify._edited_match`: `tests/test_oracle.py` is satisfied by
    `uv run pytest tests/test_oracle.py -q` and by a bare `test_oracle.py`, but NOT by
    `test_oracle_helpers.py`. Substring matching would let a longer neighbouring filename pass.

    An UNFILTERED whole-suite run also satisfies it, because it demonstrably executed the oracle. That is
    the one deliberate loosening in this gate, and it is a superset argument rather than a concession —
    a narrowed run still has to name the oracle.
    """
    ref = (oracle_ref or "").strip().strip("/")
    if not ref:
        return False
    if _is_unfiltered_suite_run(command):
        return True
    base = ref.rsplit("/", 1)[-1]
    for tok in re.split(r"[\s;&|()'\"]+", command or ""):
        t = tok.strip().strip("/")
        if not t:
            continue
        if t == ref or t.endswith("/" + ref) or t == base or t.endswith("/" + base):
            return True
    return False


def execution_grounded(transcript_path: str | None, claimed: dict | None,
                       oracle_ref: str | None = None) -> dict[str, Any]:
    """Corroborate a candidate's claimed green run against its RAW session log (engine.jsonl_verify) instead of
    taking its word for it. `cascade_result` is a dict the session hands us about itself — a session can type
    `{"passed": true}` for free. The transcript is not free: a test RUNNER has to appear in the log AND its captured
    tool_result has to show no failure.

    Fail-closed in three distinct ways, each a route someone would otherwise take:
      - no transcript at all            → silence is not corroboration
      - a claim that asserts nothing    → an empty claim corroborates VACUOUSLY in jsonl_verify (it only checks keys
                                          that are PRESENT), so `tests_run is True` must be asserted explicitly
      - a transcript that disagrees     → over-claimed 'done'
    Returns {grounded: bool, reason: str, verify?: {...}}."""
    if not transcript_path:
        return {"grounded": False,
                "reason": "not execution-grounded — no transcript_path was supplied, so the claimed pass is "
                          "self-report only (fail-closed)"}
    c = claimed if isinstance(claimed, dict) else {}
    if c.get("tests_run") is not True:
        return {"grounded": False,
                "reason": "not execution-grounded — the claim does not assert `tests_run: True`, and an empty "
                          "claim corroborates vacuously (fail-closed)"}
    try:
        v = jsonl_verify.verify(transcript_path, c)
    except Exception as e:      # noqa: BLE001 — an unreadable/garbage transcript is a REFUSAL, never an exception
        return {"grounded": False, "reason": f"not execution-grounded — transcript unreadable: {e!r}"}
    if not v.get("all_corroborated"):
        return {"grounded": False, "verify": v,
                "reason": "not execution-grounded — the raw session log does not corroborate the claimed run "
                          "(no test runner ran, or its result showed failure)"}
    # Fourth refusal: a green run is not evidence unless it was THE SEALED ORACLE that ran. Without this,
    # `pytest tests/test_trivial.py` corroborates a claim about any capability at all — the gate would
    # verify that something passed, not that the grader passed. Fail-closed: when a caller names an
    # oracle_ref, a passing command must reference it. (No oracle_ref → prior behaviour, so the
    # non-flower loop path is unchanged.)
    if oracle_ref:
        passing = v.get("actions", {}).get("passing_test_commands") or []
        if not any(_names_oracle(cmd, oracle_ref) for cmd in passing):
            return {"grounded": False, "verify": v,
                    "reason": f"not execution-grounded — a test runner passed, but none of them ran the sealed "
                              f"oracle {oracle_ref!r}. A green run of something else is not evidence about "
                              f"this capability (fail-closed)."}
    return {"grounded": True, "verify": v, "reason": "execution-grounded — the raw session log shows the run"}


def advance_item(conn: sqlite3.Connection, item_id: int, *, cascade_result: dict | None = None,
                 critic_verdict: dict | None = None, checkpoint_decision: dict | None = None,
                 built_by: str | None = None, scored_by: str | None = None,
                 transcript_path: str | None = None, claimed: dict | None = None,
                 require_grounding: bool = False, worktree_branch: str | None = None,
                 max_attempts: int = DEFAULT_MAX_ATTEMPTS) -> dict[str, Any]:
    """Decide a work-item's next status from its build/verify evidence. The driver has already recorded the attempt
    (`run.record_attempt`) and supplies the independent scorer's cascade_result + cub-critic verdict + the checkpoint
    classification, plus WHO built it (`built_by`) and WHO scored it (`scored_by`) — which must differ (separation of
    duty is enforced here, not just in the skill).

    `transcript_path` + `claimed` bind the evidence to the candidate's RAW session log. Whenever a transcript is
    supplied it MUST corroborate (a supplied-but-uncorroborated transcript fails closed — it is worse evidence than
    none, not better). `require_grounding=True` — which the flower path always passes — additionally makes the
    ABSENCE of a transcript a refusal. The result is recorded on the verdict as `execution_grounded`, and
    bin/flower-merge refuses to merge anything whose verdict is not grounded True.

    Returns {status, reason, score?}."""
    item = run_store.get(conn, item_id)
    if item is None:
        raise ValueError(f"no work-item {item_id}")

    # STICKY TERMINAL (audit CRITICAL): once an item is done/dead/escalated it is SETTLED. A repeated call — a retried
    # MCP call, a duplicate dispatch, a resumed session (all of which this loop's resumable design invites) — must NOT
    # re-derive its status. Without this, a second bare re-verify (no checkpoint_decision) silently flipped an
    # ESCALATED (human-flagged, irreversible) item to done and destroyed the escalation verdict.
    if item["status"] in run_store.TERMINAL:
        return {"status": item["status"], "reason": f"already {item['status']} — terminal, no-op (sticky)"}

    # A meaningful branch overrides a green build: an irreversible / over-scope / novel item ESCALATES to the user even
    # if it verified — the loop must not auto-complete something the checkpoint flagged.
    if (checkpoint_decision or {}).get("decision") == "escalate":
        run_store.set_status(conn, item_id, "escalated",
                             verdict={"checkpoint": checkpoint_decision, "score": tournament.score(
                                 cascade_result or {}, critic_verdict or {})})
        return {"status": "escalated", "reason": "checkpoint escalate — " + str(checkpoint_decision.get("reason"))}

    sc = tournament.score(cascade_result or {}, critic_verdict or {})
    independent = _independently_scored(built_by, scored_by)

    # EXECUTION GROUNDING. Checked whenever a transcript is offered, and REQUIRED when require_grounding is set.
    # A supplied transcript that fails to corroborate always sinks the item — you cannot improve your odds by
    # attaching a bad log, nor by attaching none once grounding is required.
    ground = execution_grounded(transcript_path, claimed)
    grounding_applies = require_grounding or transcript_path is not None
    if grounding_applies and not ground["grounded"]:
        sc = {**sc, "verified": False, "reason": ground["reason"]}

    if sc["verified"] and independent:
        run_store.set_status(conn, item_id, "done",
                             verdict={"score": sc, "critic": critic_verdict, "built_by": built_by,
                                      "scored_by": scored_by,
                                      "execution_grounded": bool(grounding_applies and ground["grounded"]),
                                      "transcript_path": transcript_path, "claimed": claimed,
                                      "verify": ground.get("verify")},
                             worktree_branch=worktree_branch)
        return {"status": "done", "reason": "verified — cascade passed, critic affirmed, independently scored"
                + (", execution-grounded" if grounding_applies else " (NOT execution-grounded — no run log)"),
                "score": sc["score"], "execution_grounded": bool(grounding_applies and ground["grounded"])}
    if sc["verified"] and not independent:
        # cascade+critic look green but the evidence is NOT independent (self-scored / unknown provenance). Fail
        # closed — do NOT mark done; treat exactly like an unverified attempt (retry/dead below).
        sc = {**sc, "verified": False, "reason": "not independently scored — need a NAMED scorer != a NAMED builder"}

    # keep the branch on the row even on a retry, so a later attempt/merge can still find the worktree
    if worktree_branch:
        run_store.set_status(conn, item_id, item["status"], worktree_branch=worktree_branch)

    why = f" — {sc['reason']}" if sc.get("reason") else ""
    attempts = item["attempts"]
    if attempts >= max_attempts:
        run_store.set_status(conn, item_id, "dead", verdict={"reason": "exhausted attempts", "last_score": sc})
        return {"status": "dead", "reason": f"not verified after {attempts} attempt(s) — gave up{why}",
                "score": sc["score"]}
    run_store.set_status(conn, item_id, "pending")     # back to the ready-set for another wave
    return {"status": "pending", "reason": f"not verified — retry ({attempts}/{max_attempts}){why}",
            "score": sc["score"]}
