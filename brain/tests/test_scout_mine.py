"""Mining tool-scout dispatches out of raw transcripts — the scoreboard's writer.

This exists because store/tool_recommendations shipped with nothing calling it, which is the same
orphan failure as propose_bolder and bin/flower-merge. The obvious alternative — have the directive ask
the session to self-report — was rejected: the prompt-coach asked on 2,785 prompts and got compliance
1 time in 42. The transcript cannot forget, so the transcript is the source.
"""

import json

from ambient.engine import scout_mine as sm
from ambient.store import tool_recommendations as tr

REQUEST = "make the chart not stink, try a few different riffs"

REPLY_TWO = """TOOLS: 2
1. `dataviz` [skill/light] — Skill tool, name `dataviz`
   why: gives chart FORM variation instead of restyling the same chart.
2. `hallmark` [skill/medium] — Skill tool, name `hallmark`
   why: page-level design polish once the chart form is settled.
"""

REPLY_NONE = """TOOLS: 0
why: a definitional question with no repo and no artifact to produce.
"""


def _line(**kw):
    return json.dumps(kw)


def _transcript(tmp_path, name, blocks):
    p = tmp_path / f"{name}.jsonl"
    p.write_text("\n".join(_line(message={"content": [b]}) for b in blocks) + "\n")
    return p


def _scout_exchange(reply, request=REQUEST, uid="u1", tool="Agent"):
    return [
        {"type": "tool_use", "id": uid, "name": tool,
         "input": {"subagent_type": "tool-scout", "prompt": request}},
        {"type": "tool_result", "tool_use_id": uid,
         "content": [{"type": "text", "text": reply}]},
    ]


# --------------------------------------------------------------------- parsing

def test_parses_ranked_picks_with_reasons():
    picks = sm.parse_scout_output(REPLY_TWO)
    assert [p["tool"] for p in picks] == ["dataviz", "hallmark"]
    assert [p["rank"] for p in picks] == [1, 2]
    assert picks[0]["kind"] == "skill"
    assert "FORM variation" in picks[0]["reason"]


def test_a_no_pick_becomes_one_honest_none_row():
    """"The scout ran and found nothing" must be recorded, or every dispatch looks like it found
    something and the used-rate becomes unreadable."""
    picks = sm.parse_scout_output(REPLY_NONE)
    assert len(picks) == 1 and picks[0]["tool"] == "(none)"
    assert "definitional" in picks[0]["reason"]


def test_text_without_the_contract_yields_nothing():
    assert sm.parse_scout_output("I think you should probably use hallmark for this") == []
    assert sm.parse_scout_output("") == []


# --------------------------------------------------------------------- mining a session

def test_mines_a_dispatch_and_records_it(store, tmp_path):
    p = _transcript(tmp_path, "sess-a", _scout_exchange(REPLY_TWO))
    got = sm.mine_session(store, p)
    assert got["recorded"] == 2
    s = tr.summary(store)
    assert s["dispatches"] == 1
    assert {t["tool"] for t in s["tools"]} == {"dataviz", "hallmark"}


def test_a_pick_invoked_AFTER_the_scout_counts_as_used(store, tmp_path):
    blocks = _scout_exchange(REPLY_TWO) + [
        {"type": "tool_use", "id": "u2", "name": "Skill", "input": {"skill": "dataviz"}}]
    sm.mine_session(store, _transcript(tmp_path, "sess-b", blocks))
    tools = {t["tool"]: t for t in tr.summary(store)["tools"]}
    assert tools["dataviz"]["used"] == 1
    assert tools["hallmark"]["used"] == 0, "a pick that was not invoked must grade as declined"


def test_a_pick_invoked_BEFORE_the_scout_does_not_count(store, tmp_path):
    """Crediting prior use would inflate the rate with things the session was already doing — which is
    the one way to make an aggressive recommender look effective while changing nothing."""
    blocks = [{"type": "tool_use", "id": "u0", "name": "Skill", "input": {"skill": "dataviz"}}] \
        + _scout_exchange(REPLY_TWO)
    sm.mine_session(store, _transcript(tmp_path, "sess-c", blocks))
    tools = {t["tool"]: t for t in tr.summary(store)["tools"]}
    assert tools["dataviz"]["used"] == 0


def test_an_agent_dispatch_counts_as_using_an_agent_pick(store, tmp_path):
    reply = "TOOLS: 1\n1. `scout` [agent/medium] — Agent tool\n   why: proposes another path.\n"
    blocks = _scout_exchange(reply) + [
        {"type": "tool_use", "id": "u2", "name": "Task", "input": {"subagent_type": "scout"}}]
    sm.mine_session(store, _transcript(tmp_path, "sess-d", blocks))
    assert tr.summary(store)["tools"][0]["used"] == 1


def test_a_plugin_prefixed_agent_still_matches(store, tmp_path):
    reply = "TOOLS: 1\n1. `cub-critic` [agent/medium] — Agent tool\n   why: falsifies the result.\n"
    blocks = _scout_exchange(reply) + [
        {"type": "tool_use", "id": "u2", "name": "Task", "input": {"subagent_type": "cub:cub-critic"}}]
    sm.mine_session(store, _transcript(tmp_path, "sess-e", blocks))
    assert tr.summary(store)["tools"][0]["used"] == 1


def test_an_mcp_pick_is_matched_by_server_name(store, tmp_path):
    reply = ("TOOLS: 1\n1. `code-review-graph` [mcp/light] — call its tools\n"
             "   why: finds the callers grep cannot.\n")
    blocks = _scout_exchange(reply) + [
        {"type": "tool_use", "id": "u2", "name": "mcp__code-review-graph__query_graph_tool",
         "input": {}}]
    sm.mine_session(store, _transcript(tmp_path, "sess-f", blocks))
    assert tr.summary(store)["tools"][0]["used"] == 1


def test_a_non_scout_subagent_is_not_mistaken_for_a_dispatch(store, tmp_path):
    blocks = [{"type": "tool_use", "id": "u1", "name": "Task",
               "input": {"subagent_type": "general-purpose", "prompt": "do a thing"}},
              {"type": "tool_result", "tool_use_id": "u1",
               "content": [{"type": "text", "text": REPLY_TWO}]}]
    sm.mine_session(store, _transcript(tmp_path, "sess-g", blocks))
    assert tr.summary(store)["recommendations"] == 0


def test_mining_is_idempotent(store, tmp_path):
    """Re-running must not double-count or re-grade — record is keyed on the prompt sha and mark_used
    only ever fills a NULL."""
    p = _transcript(tmp_path, "sess-h", _scout_exchange(REPLY_TWO) + [
        {"type": "tool_use", "id": "u2", "name": "Skill", "input": {"skill": "dataviz"}}])
    sm.mine_session(store, p)
    first = tr.summary(store)
    sm.mine_session(store, p)
    second = tr.summary(store)
    assert second["dispatches"] == first["dispatches"]
    assert {t["tool"]: t["used"] for t in second["tools"]} == \
           {t["tool"]: t["used"] for t in first["tools"]}


def test_a_corrupt_transcript_line_is_survived(store, tmp_path):
    p = tmp_path / "sess-i.jsonl"
    good = _scout_exchange(REPLY_TWO)
    p.write_text("not json at all\n" + "\n".join(json.dumps({"message": {"content": [b]}})
                                                 for b in good) + "\n")
    assert sm.mine_session(store, p)["recorded"] == 2


def test_an_unreadable_transcript_returns_zero_not_an_exception(store, tmp_path):
    assert sm.mine_session(store, tmp_path / "does-not-exist.jsonl") == {"recorded": 0, "graded": 0}


def test_two_dispatches_in_one_session_are_both_recorded(store, tmp_path):
    blocks = _scout_exchange(REPLY_TWO, uid="u1") + \
        _scout_exchange(REPLY_NONE, request="what is a SAFE", uid="u2")
    sm.mine_session(store, _transcript(tmp_path, "sess-j", blocks))
    s = tr.summary(store)
    assert s["dispatches"] == 2
    assert s["no_pick_dispatches"] == 1


# --- format drift, from the first real dispatch --------------------------------------------------

REPLY_DRIFTED = """Looking at the request, the right move is to surface liveness tools.

TOOLS: 3
1. /ambient [light] — Drain the full queue in one pass
   why: shows what is flowing, not what is configured.
2. `code-review-graph` MCP [light] — Map the batch components
   why: tells you orphaned vs wired.
3. /cub-status [light] — Summarize autonomous jobs
   why: async daemons need a status read.

These skip shallower alternatives like /friction.
"""


def test_drifted_format_from_the_first_live_dispatch_still_parses():
    """THE bug the first real dispatch exposed. The scout wrote `[light]` where the contract asks for
    `[kind/cost]`, wrapped in prose — and the strict parser returned a `(none)` row for a TOOLS: 3
    reply. That under-counts real picks AND inflates the honest-no-pick rate, so the scoreboard would
    have hidden precisely the problem it exists to reveal."""
    picks = sm.parse_scout_output(REPLY_DRIFTED)
    assert [p["tool"] for p in picks] == ["ambient", "code-review-graph", "cub-status"]
    assert [p["rank"] for p in picks] == [1, 2, 3]
    assert all(p["reason"] for p in picks)


def test_a_leading_slash_is_stripped_and_read_as_a_command():
    picks = sm.parse_scout_output("TOOLS: 1\n1. /ambient [light] — x\n   why: y\n")
    assert picks[0]["tool"] == "ambient" and picks[0]["kind"] == "command"


def test_a_cost_only_bracket_does_not_land_in_the_kind_field():
    for p in sm.parse_scout_output(REPLY_DRIFTED):
        assert p["kind"] not in ("light", "medium", "heavy"), "cost leaked into the kind column"


def test_a_header_count_with_no_parseable_picks_is_LOUD_not_a_no_pick():
    """A mismatch between the scout's own count and what parsed is format drift, and it must be visible
    in scout-eval rather than laundered into "the scout found nothing"."""
    picks = sm.parse_scout_output("TOOLS: 2\njust prose, no numbered picks at all\n")
    assert len(picks) == 1 and picks[0]["tool"] == "(unparsed)"
    assert "did not parse" in picks[0]["reason"]


def test_a_genuine_zero_is_still_recorded_as_none_not_unparsed():
    picks = sm.parse_scout_output("TOOLS: 0\nwhy: plain Claude answers this.\n")
    assert picks[0]["tool"] == "(none)"


def test_contract_format_still_parses(store, tmp_path):
    """Tolerance must not break the documented shape."""
    picks = sm.parse_scout_output(REPLY_TWO)
    assert [p["tool"] for p in picks] == ["dataviz", "hallmark"]
    assert [p["kind"] for p in picks] == ["skill", "skill"]


def test_both_Agent_and_Task_dispatch_names_are_recognised(store, tmp_path):
    """Measured against a real transcript: this harness records subagent dispatch as `Agent`, and the
    miner originally matched only `Task` — finding ZERO of four real dispatches that were plainly
    there. Hardcoding one harness's tool name is how a writer silently records nothing."""
    for i, tool in enumerate(("Agent", "Task")):
        p = _transcript(tmp_path, f"sess-tool-{i}",
                        _scout_exchange(REPLY_NONE, request=f"req-{i}", tool=tool))
        assert sm.mine_session(store, p)["recorded"] == 1, f"{tool} dispatch was not recognised"
