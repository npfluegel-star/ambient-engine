"""Back-filling `route_decisions.complied` from raw transcripts.

The router injected on every prompt and `complied` was NULL on all 128 rows — the column and
`mark_complied()` existed and nothing called them. These tests pin the four things that make the
back-fill trustworthy: only AFTER the directive counts, `plain`/`none` stay NULL as NOT APPLICABLE
(never a fabricated 0), both `Agent` and `Task` dispatch names are seen, and re-mining changes nothing.
"""

import json

import pytest

from ambient.engine import route_mine as rm
from ambient.store import route_decisions as rd

PROMPT_CUB = "refactor the fetch hook and wire the retry into db.py"
PROMPT_FLOWER = "overhaul the whole deck, give me a few different designs"
PROMPT_PLAIN = "keep tightening the copy on the second section"


def _u(text):
    return {"type": "user", "message": {"content": [{"type": "text", "text": text}]}}


def _a(*blocks):
    return {"type": "assistant", "message": {"content": list(blocks)}}


def _use(name, **inp):
    return {"type": "tool_use", "id": "t1", "name": name, "input": inp}


def _transcript(tmp_path, session_id, msgs):
    p = tmp_path / f"{session_id}.jsonl"
    p.write_text("\n".join(json.dumps(m) for m in msgs) + "\n")
    return p


def _row(store, prompt, route, session_id="sess-a", blocks=None):
    return rd.record(store, {"session_id": session_id, "prompt_sha": rd.sha(prompt), "route": route,
                             "tokens_injected": 180, "blocks": blocks if blocks is not None else [route]})


def _complied(store, rid):
    return store.execute("SELECT complied FROM route_decisions WHERE id=?", (rid,)).fetchone()[0]


def _scouted(store, rid):
    return store.execute("SELECT scout_dispatched FROM route_decisions WHERE id=?", (rid,)).fetchone()[0]


# ---------------------------------------------------------------- the cub directive

def test_a_complied_cub_route_is_marked_1(store, tmp_path):
    rid = _row(store, PROMPT_CUB, "cub")
    t = _transcript(tmp_path, "sess-a", [_u(PROMPT_CUB), _a(_use("Skill", skill="cub:cub-do"))])
    assert rm.mine_session(store, t) == {"complied": 1, "scout": 0, "not_applicable": 0}
    assert _complied(store, rid) == 1


def test_a_non_complied_cub_route_is_marked_0(store, tmp_path):
    """The honest zero: the directive went out, the session did something else. This is the case the
    whole loop exists to reveal, so it must not be silently left NULL."""
    rid = _row(store, PROMPT_CUB, "cub")
    t = _transcript(tmp_path, "sess-a",
                    [_u(PROMPT_CUB), _a(_use("Agent", subagent_type="general-purpose", prompt="go read"))])
    rm.mine_session(store, t)
    assert _complied(store, rid) == 0


def test_cub_work_before_the_directive_does_not_count(store, tmp_path):
    """Crediting earlier activity would manufacture compliance out of work already underway."""
    rid = _row(store, PROMPT_CUB, "cub")
    t = _transcript(tmp_path, "sess-a", [_a(_use("Skill", skill="cub:cub-do")), _u(PROMPT_CUB)])
    rm.mine_session(store, t)
    assert _complied(store, rid) == 0


def test_a_cub_slash_command_counts(store, tmp_path):
    rid = _row(store, PROMPT_CUB, "cub")
    t = _transcript(tmp_path, "sess-a",
                    [_u(PROMPT_CUB), _u("<command-name>/cub:cub-do</command-name>")])
    rm.mine_session(store, t)
    assert _complied(store, rid) == 1


def test_merely_mentioning_the_command_does_not_count(store, tmp_path):
    """Prose about `/cub-do` is not running it — matching bare text would inflate the rate."""
    rid = _row(store, PROMPT_CUB, "cub")
    t = _transcript(tmp_path, "sess-a",
                    [_u(PROMPT_CUB), _a({"type": "text", "text": "I could use /cub-do here."})])
    rm.mine_session(store, t)
    assert _complied(store, rid) == 0


def test_the_cub_cli_in_bash_counts_but_a_path_does_not(store, tmp_path):
    yes = _row(store, PROMPT_CUB, "cub", session_id="s-yes")
    no = _row(store, PROMPT_CUB, "cub", session_id="s-no")
    t1 = _transcript(tmp_path, "s-yes",
                     [_u(PROMPT_CUB), _a(_use("Bash", command="cd ~/x && cub job create --brief b"))])
    t2 = _transcript(tmp_path, "s-no", [_u(PROMPT_CUB), _a(_use("Bash", command="ls ~/cub-notes"))])
    rm.mine_session(store, t1)
    rm.mine_session(store, t2)
    assert (_complied(store, yes), _complied(store, no)) == (1, 0)


def test_inspecting_cub_is_not_driving_cub(store, tmp_path):
    """The first live mine graded a cub route COMPLIED because the session ran `cub doctor` while
    auditing cub itself — a false 100% on n=1. Only the job-driving verbs count."""
    rid = _row(store, PROMPT_CUB, "cub")
    t = _transcript(tmp_path, "sess-a",
                    [_u(PROMPT_CUB), _a(_use("Bash", command="cd ~/Desktop/C-U-B && cub doctor | tail -2")),
                     _a(_use("Bash", command="cub review-next --limit 2"))])
    rm.mine_session(store, t)
    assert _complied(store, rid) == 0


# ---------------------------------------------------------------- the flower directive

def test_a_flower_route_complies_via_flower_tick(store, tmp_path):
    rid = _row(store, PROMPT_FLOWER, "flower")
    t = _transcript(tmp_path, "sess-a",
                    [_u(PROMPT_FLOWER), _a(_use("mcp__ambient__start_run", goal="x")),
                     _a(_use("mcp__ambient__flower_tick"))])
    rm.mine_session(store, t)
    assert _complied(store, rid) == 1


def test_a_flower_route_complies_via_concurrent_dispatches(store, tmp_path):
    rid = _row(store, PROMPT_FLOWER, "flower")
    t = _transcript(tmp_path, "sess-a",
                    [_u(PROMPT_FLOWER), _a(_use("Agent", subagent_type="general-purpose"),
                                           _use("Agent", subagent_type="Explore"))])
    rm.mine_session(store, t)
    assert _complied(store, rid) == 1


def test_scout_dispatches_alone_do_not_satisfy_the_flower(store, tmp_path):
    """Three tool-scout dispatches are compliance with the SCOUT directive, not with the flower's
    'open petals concurrently'. Counting them would credit the flower for another block's work."""
    rid = _row(store, PROMPT_FLOWER, "flower", blocks=["scout", "flower"])
    t = _transcript(tmp_path, "sess-a",
                    [_u(PROMPT_FLOWER), _a(_use("Agent", subagent_type="tool-scout"),
                                           _use("Agent", subagent_type="tool-scout"))])
    rm.mine_session(store, t)
    assert _complied(store, rid) == 0
    assert _scouted(store, rid) == 1


# ---------------------------------------------------------------- not applicable

@pytest.mark.parametrize("route", ["plain", "none"])
def test_plain_and_none_stay_null_because_nothing_was_asked(store, tmp_path, route):
    """NULL here means NOT APPLICABLE. `plain` injects recall (information) and `none` injects nothing,
    so there is no directive to comply with — a 0 would be a fabricated verdict."""
    rid = _row(store, PROMPT_PLAIN, route, blocks=[])
    t = _transcript(tmp_path, "sess-a", [_u(PROMPT_PLAIN), _a({"type": "text", "text": "ok"})])
    got = rm.mine_session(store, t)
    assert _complied(store, rid) is None
    assert got["not_applicable"] == 1
    s = rd.summary(store)
    assert s["not_applicable"] == 1 and s["applicable"] == 0
    assert [r["applicable"] for r in s["routes"]] == [False]


def test_summary_separates_not_applicable_from_a_real_rate(store, tmp_path):
    cub = _row(store, PROMPT_CUB, "cub")
    _row(store, PROMPT_PLAIN, "plain", blocks=[])
    t = _transcript(tmp_path, "sess-a",
                    [_u(PROMPT_CUB), _a(_use("Skill", skill="cub:cub-do")), _u(PROMPT_PLAIN)])
    rm.mine_session(store, t)
    s = rd.summary(store)
    assert _complied(store, cub) == 1
    assert s["applicable"] == 1 and s["not_applicable"] == 1 and s["graded"] == 1
    assert [r for r in s["routes"] if r["route"] == "cub"][0]["compliance"] == 1.0
    assert [r for r in s["routes"] if r["route"] == "plain"][0]["compliance"] is None
    assert "1 of 1" in s["compliance_note"]


# ---------------------------------------------------------------- the scout directive

def test_the_scout_directive_is_measured_on_a_none_route(store, tmp_path):
    """The scout block rides on EVERY route (AMBIENT_SCOUT=all), so it has to be measurable on rows
    whose own route asks for nothing — without forcing a verdict into `complied`."""
    rid = _row(store, PROMPT_PLAIN, "none", blocks=["scout"])
    t = _transcript(tmp_path, "sess-a",
                    [_u(PROMPT_PLAIN), _a(_use("Agent", subagent_type="tool-scout", prompt="x"))])
    rm.mine_session(store, t)
    assert _complied(store, rid) is None
    assert _scouted(store, rid) == 1
    assert rd.summary(store)["scout"] == {"emitted": 1, "graded": 1, "dispatched": 1, "rate": 1.0}


def test_no_scout_dispatch_is_a_zero_not_a_null(store, tmp_path):
    rid = _row(store, PROMPT_CUB, "cub", blocks=["scout", "cub"])
    t = _transcript(tmp_path, "sess-a", [_u(PROMPT_CUB), _a(_use("Skill", skill="cub:cub-do"))])
    rm.mine_session(store, t)
    assert (_complied(store, rid), _scouted(store, rid)) == (1, 0)
    assert rd.summary(store)["scout"]["rate"] == 0.0


def test_a_later_scout_dispatch_after_the_next_ask_does_not_count(store, tmp_path):
    """"FIRST, before any build" is a this-turn instruction: the window closes at the next routed ask."""
    first = _row(store, PROMPT_PLAIN, "none", blocks=["scout"])
    _row(store, PROMPT_CUB, "cub", blocks=["scout", "cub"])
    t = _transcript(tmp_path, "sess-a",
                    [_u(PROMPT_PLAIN), _u(PROMPT_CUB),
                     _a(_use("Agent", subagent_type="tool-scout", prompt="x"))])
    rm.mine_session(store, t)
    assert _scouted(store, first) == 0


# ---------------------------------------------------------------- harness details

@pytest.mark.parametrize("dispatch", ["Agent", "Task"])
def test_both_dispatch_tool_names_are_seen(store, tmp_path, dispatch):
    """A hardcoded `Task` found ZERO of four real dispatches in this harness, which records `Agent`."""
    rid = _row(store, PROMPT_FLOWER, "flower", blocks=["scout", "flower"])
    t = _transcript(tmp_path, "sess-a",
                    [_u(PROMPT_FLOWER), _a(_use(dispatch, subagent_type="tool-scout"))])
    rm.mine_session(store, t)
    assert _scouted(store, rid) == 1


def test_a_cub_subagent_dispatch_counts_under_either_name(store, tmp_path):
    a = _row(store, PROMPT_CUB, "cub", session_id="s-agent")
    b = _row(store, PROMPT_CUB, "cub", session_id="s-task")
    for sid, tool in (("s-agent", "Agent"), ("s-task", "Task")):
        t = _transcript(tmp_path, sid,
                        [_u(PROMPT_CUB), _a(_use(tool, subagent_type="cub:cub-orchestrator"))])
        rm.mine_session(store, t)
    assert (_complied(store, a), _complied(store, b)) == (1, 1)


def test_a_corrupt_transcript_line_does_not_stop_the_mine(store, tmp_path):
    rid = _row(store, PROMPT_CUB, "cub")
    p = tmp_path / "sess-a.jsonl"
    p.write_text("\n".join([json.dumps(_u(PROMPT_CUB)), "{not json at all",
                            json.dumps(_a(_use("Skill", skill="cub:cub-do")))]) + "\n")
    rm.mine_session(store, p)
    assert _complied(store, rid) == 1


def test_a_string_content_user_message_is_still_a_prompt(store, tmp_path):
    """Real transcripts write user content as a bare string as often as a block list."""
    rid = _row(store, PROMPT_CUB, "cub")
    t = _transcript(tmp_path, "sess-a", [{"type": "user", "message": {"content": PROMPT_CUB}},
                                         _a(_use("Skill", skill="cub:cub-do"))])
    rm.mine_session(store, t)
    assert _complied(store, rid) == 1


def test_rows_for_another_session_are_untouched(store, tmp_path):
    mine = _row(store, PROMPT_CUB, "cub", session_id="sess-a")
    other = _row(store, PROMPT_CUB, "cub", session_id="sess-b")
    t = _transcript(tmp_path, "sess-a", [_u(PROMPT_CUB), _a(_use("Skill", skill="cub:cub-do"))])
    rm.mine_session(store, t)
    assert (_complied(store, mine), _complied(store, other)) == (1, None)


# ---------------------------------------------------------------- idempotency

def test_mining_twice_changes_nothing(store, tmp_path, monkeypatch):
    """scout_mine needed a UNIQUE index because it INSERTs and re-mining doubled counts. This one only
    UPDATEs rows the router already wrote — but the counters must also stop reporting work on run two,
    or `route-eval` would look like it found something new every time it was run."""
    monkeypatch.setattr(rm, "PROJECTS", tmp_path)
    _row(store, PROMPT_CUB, "cub", blocks=["scout", "cub"])
    _row(store, PROMPT_PLAIN, "plain", blocks=[])
    _transcript(tmp_path, "sess-a",
                [_u(PROMPT_CUB), _a(_use("Agent", subagent_type="tool-scout")),
                 _a(_use("Skill", skill="cub:cub-do")), _u(PROMPT_PLAIN)])
    first = rm.mine(store, limit=10)
    s1 = rd.summary(store)
    second = rm.mine(store, limit=10)
    s2 = rd.summary(store)
    assert first["complied"] == 1 and first["scout"] == 1
    assert second["complied"] == 0 and second["scout"] == 0        # nothing left to change
    assert (s1["graded"], s1["scout"]) == (s2["graded"], s2["scout"])
    assert s1["routes"] == s2["routes"]


def test_mine_reports_sessions_that_can_never_be_judged(store, tmp_path, monkeypatch):
    """84 of the live rows carry a synthetic session_id (`s1`, `audit1`) written by tests and audit
    scripts against the real DB. No transcript exists, so they are UNMEASURABLE, not unmeasured — and
    the report must say so rather than let them dilute a rate."""
    monkeypatch.setattr(rm, "PROJECTS", tmp_path)
    _row(store, PROMPT_CUB, "cub", session_id="sess-a")
    _row(store, PROMPT_CUB, "cub", session_id="s1")
    _transcript(tmp_path, "sess-a", [_u(PROMPT_CUB), _a(_use("Skill", skill="cub:cub-do"))])
    got = rm.mine(store, limit=10)
    assert got["sessions"] == 1 and got["no_transcript"] == 1


def test_mine_is_safe_with_no_projects_directory(store, tmp_path, monkeypatch):
    monkeypatch.setattr(rm, "PROJECTS", tmp_path / "nope")
    _row(store, PROMPT_CUB, "cub")
    assert rm.mine(store, limit=5)["sessions"] == 0
