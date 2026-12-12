"""Drive-like-me: retrieval + preamble assembly (read-only, model-free, empty-safe)."""

from ambient.engine import drive_like_me
from ambient.store import judgments, styles


def _j(store, kind, steer, **kw):
    judgments.insert(store, {"kind": kind, "steer": steer, "provenance": "in_moment", **kw})


def _accept_style(store, sig="style:verify-before-commit", principle="Run tests before committing code."):
    sid = styles.insert(store, {"signature": sig, "kind": "style", "source": "detector",
                                "principle": principle, "frequency": 10, "applicable_n": 12,
                                "consistency": 0.9, "evidence": {"metrics": {}, "note": ""},
                                "provenance": []})
    styles.grade(store, sid, "accept")


def test_relevant_matches_are_overlap_only(store):
    _j(store, "correction", "no, use the existing parser util, don't write a new one")
    _j(store, "taste", "that gradient is AI slop, tone it down")
    res = drive_like_me.relevant(store, "I wrote a new parser helper function", limit=5)
    assert res["matches"][0]["steer"].startswith("no, use the existing parser")
    assert res["matches"][0]["score"] >= 1
    assert all(m["score"] > 0 for m in res["matches"])  # matches are genuine overlap only


def test_no_overlap_yields_no_matches_only_background(store):
    # THE C5 FIX: no keyword overlap → matches EMPTY (nothing to silently fix), recent = background.
    _j(store, "correction", "fix the flaky auth test")
    _j(store, "rebuild", "scrap this and rebuild from scratch")
    res = drive_like_me.relevant(store, "xyzzy plugh frobnicate", limit=5)
    assert res["matches"] == []                         # never present a non-match as relevant
    assert res["recent"] and res["recent"][0]["kind"] == "rebuild"  # background only


def test_relevant_empty_corpus(store):
    assert drive_like_me.relevant(store, "anything") == {"matches": [], "recent": []}


def test_preamble_assembles_styles_judgments_and_protocol(store):
    _accept_style(store)
    _j(store, "rebuild", "go three steps back and rebuild the framing")
    pre = drive_like_me.preamble(store)
    assert "Run tests before committing code." in pre        # accepted style
    assert "rebuild the framing" in pre                       # redline pattern
    assert "check_judgment" in pre                            # the self-check protocol
    assert "never hard-block" in pre.lower() or "hard-block" in pre.lower()


def test_preamble_empty_still_has_protocol(store):
    pre = drive_like_me.preamble(store)
    assert "check_judgment" in pre  # protocol always present, even with an empty corpus


def _wide_sessions(n_good=2, n_miss=2):
    from ambient.corner.detectors import Session, ToolCall
    wide = [f"a{i}.py" for i in range(9)]

    def sess(sid, agent):
        calls = [ToolCall("Edit", {"file_path": f}, i) for i, f in enumerate(wide)]
        if agent:
            calls.append(ToolCall("Agent", {}, 99))
        return Session(session_id=sid, path="x", tool_calls=calls)

    return [sess(f"g{i}", True) for i in range(n_good)] + [sess(f"m{i}", False) for i in range(n_miss)]


def test_frontier_surfaces_underexecuted_playbook_move(store):
    _accept_style(store, sig="style:subagent-fan-out", principle="fan out on wide changes")
    fr = drive_like_me.frontier(store, sessions=_wide_sessions())  # 2 good / 4 applicable → gap 0.5
    fan = [f for f in fr if f["technique"] == "subagent-fan-out"]
    assert fan and fan[0]["gap"] >= 0.15 and fan[0]["rung"]
    assert "move" not in fan[0]  # NO live-template text (the {evidence} leak is gone)


def test_preamble_includes_frontier_upgrade_no_leak(store):
    _accept_style(store, sig="style:subagent-fan-out", principle="fan out on wide changes")
    pre = drive_like_me.preamble(store, sessions=_wide_sessions())
    assert "Frontier upgrades" in pre and "subagent-fan-out" in pre
    assert "only scale the mechanics" in pre   # optimize-execution-not-judgment discipline
    assert "{evidence}" not in pre             # regression: no unfilled placeholder leaks


def test_frontier_min_sample_gate(store):
    _accept_style(store, sig="style:subagent-fan-out", principle="fan out")
    # only 2 applicable sessions (< MIN_APPLICABLE_FRONTIER) → don't fire off thin data
    assert drive_like_me.frontier(store, sessions=_wide_sessions(n_good=1, n_miss=1)) == []


def test_frontier_only_maps_playbook_mechanics(store):
    # a style with NO Corner playbook technique must NOT surface as a frontier upgrade
    _accept_style(store, sig="style:what_works:imperative-true", principle="imperative prompts")
    assert drive_like_me.frontier(store, sessions=[]) == []


def test_frontier_failopen_preserves_protocol(store, monkeypatch):
    # REGRESSION: any failure inside frontier() must yield [] (never crash) AND preamble() must
    # still return the SELF_CHECK protocol — the one section that has to survive.
    from ambient.drive import gap as gapmod
    monkeypatch.setattr(gapmod, "style_gaps", lambda *a, **k: (_ for _ in ()).throw(TypeError("boom")))
    assert drive_like_me.frontier(store) == []
    assert "check_judgment" in drive_like_me.preamble(store)


def test_mcp_tools(store):
    from ambient.mcp import server
    _accept_style(store)
    _j(store, "correction", "no, keep it simpler, don't over-engineer the retry logic")
    assert "check_judgment" in server.drive_preamble()["preamble"]
    rel = server.check_judgment(context="I added a complex retry logic layer")["relevant"]
    assert rel["matches"] and "retry" in rel["matches"][0]["steer"]
