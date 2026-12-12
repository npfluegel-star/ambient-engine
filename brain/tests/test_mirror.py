"""The mirror (Prize B): style gaps + recurring-correction themes + under-used frontier + leverage."""

from ambient.corner.detectors import Session, ToolCall
from ambient.engine import mirror
from ambient.store import judgments, styles


def _sess(sid, edits=(), agents=0, plan=False):
    calls = [ToolCall("Edit", {"file_path": fp}, i + 1) for i, fp in enumerate(edits)]
    for _ in range(agents):
        calls.append(ToolCall("Agent", {}, len(calls) + 1))
    return Session(session_id=sid, path="x", tool_calls=calls,
                   permission_modes=(["plan"] if plan else []))


def _accept(store, sig, principle="do it"):
    sid = styles.insert(store, {"signature": sig, "kind": "style", "source": "detector",
                                "principle": principle, "frequency": 10, "applicable_n": 12,
                                "consistency": 0.9, "evidence": {"metrics": {}, "note": ""},
                                "provenance": []})
    styles.grade(store, sid, "accept")


def _j(store, kind, steer):
    judgments.insert(store, {"kind": kind, "steer": steer, "provenance": "in_moment"})


_WIDE = [f"a{i}.py" for i in range(9)]  # >= WIDE_FILES → fan-out applicable


def test_mirror_surfaces_gap_and_under_used_frontier(store):
    _accept(store, "style:subagent-fan-out")
    # 1 good (agents on wide change) + 1 miss (wide, no agent/plan) → consistency 0.5, gap 0.5
    sessions = [_sess("g", edits=_WIDE, agents=2), _sess("m", edits=_WIDE)]
    m = mirror.mirror(store, sessions=sessions)
    fan = [g for g in m["gaps"] if g["signature"] == "style:subagent-fan-out"][0]
    assert fan["recent_consistency"] == 0.5 and fan["gap"] == 0.5
    # subagent-fan-out is in the Corner playbook → surfaces as an under-used frontier move
    assert any(u["technique"] == "subagent-fan-out" for u in m["under_used"])
    assert m["top_leverage"]  # non-empty focus list


def test_mirror_recurring_themes(store):
    _j(store, "correction", "no, use the existing util, don't write a new util")
    _j(store, "correction", "use the shared util we already have")
    _j(store, "taste", "keep it simpler")
    m = mirror.mirror(store, sessions=[])
    themes = {t["theme"]: t["count"] for t in m["recurring"]}
    assert themes.get("util", 0) >= 2  # 'util' recurs → surfaced with its count
    assert any("util" in ex for t in m["recurring"] if t["theme"] == "util" for ex in t["examples"])


def test_mirror_empty_is_safe(store):
    m = mirror.mirror(store, sessions=[])
    assert m == {"gaps": [], "recurring": [], "under_used": [], "top_leverage": []}


def test_mirror_mcp_tool(store):
    from ambient.mcp import server
    _j(store, "correction", "no, keep the retry logic simpler, simpler is better")
    out = server.mirror()
    assert "recurring" in out and "gaps" in out and "top_leverage" in out
