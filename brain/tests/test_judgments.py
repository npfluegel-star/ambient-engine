"""Judgment store: capture the user's decision-point judgments; in_moment vs mined; dedup."""

import pytest

from ambient.store import judgments


def _j(kind="correction", steer="no, rebuild the parser as a stream", session_id="s1", **kw):
    return {"kind": kind, "steer": steer, "session_id": session_id,
            "context": "AI was patching the parser in place",
            "change": "switched to a streaming rewrite", **kw}


def test_insert_and_read_back(store):
    rid = judgments.insert(store, _j())
    assert rid
    rows = judgments.list(store)
    assert len(rows) == 1 and rows[0]["kind"] == "correction"
    assert rows[0]["provenance"] == "in_moment" and rows[0]["confidence"] == 1.0


def test_mined_defaults_lower_confidence(store):
    judgments.insert(store, _j(provenance="mined"))
    assert judgments.list(store)[0]["confidence"] == 0.5


def test_in_moment_captures_never_dropped(store):
    # REGRESSION: two DISTINCT in-moment judgments that share an 80-char opening but come from
    # different sessions must BOTH survive — the coarse dedup used to silently drop the second.
    long_open = "no, don't write a new helper, we already have a shared utility for exactly this "
    judgments.insert(store, _j(steer=long_open + "in the parser", session_id="sA"))
    judgments.insert(store, _j(steer=long_open + "in the auth service", session_id="sB"))
    assert len(judgments.list(store)) == 2
    # even with NO session_id, two in-moment calls are both kept (deliberate human signals)
    judgments.insert(store, _j(steer="same steer", session_id=None))
    judgments.insert(store, _j(steer="same steer", session_id=None))
    assert judgments.summary(store)["total"] == 4


def test_kind_validation(store):
    with pytest.raises(ValueError):
        judgments.insert(store, _j(kind="whatever"))
    with pytest.raises(ValueError):
        judgments.insert(store, {"kind": "correction", "steer": "  "})


def test_by_kind_and_summary(store):
    judgments.insert(store, _j(kind="correction", steer="a"))
    judgments.insert(store, _j(kind="rebuild", steer="b"))
    judgments.insert(store, _j(kind="rebuild", steer="c", provenance="mined"))
    assert judgments.by_kind(store) == {"correction": 1, "rebuild": 2}
    s = judgments.summary(store)
    assert s["total"] == 3
    assert s["by_provenance"] == {"in_moment": 2, "mined": 1}


def test_list_filter_by_kind(store):
    judgments.insert(store, _j(kind="taste", steer="that gradient is AI slop"))
    judgments.insert(store, _j(kind="correction", steer="use the existing util"))
    assert [r["kind"] for r in judgments.list(store, kind="taste")] == ["taste"]


def test_known_content_sigs(store):
    judgments.insert(store, _j(steer="rebuild it", session_id="sX"))
    sigs = judgments.known_content_sigs(store)
    assert any("sX" in s for s in sigs)


def test_tags_roundtrip(store):
    judgments.insert(store, _j(tags=["parser", "streaming"]))
    assert judgments.list(store)[0]["tags"] == ["parser", "streaming"]


def test_mcp_tools_roundtrip(store):
    from ambient.mcp import server
    r = server.record_judgment(kind="rebuild", steer="scrap this, rebuild from scratch",
                               context="AI was patching in place", change="streaming rewrite")
    assert r["recorded"] is True and r["kind"] == "rebuild"
    # bad kind is rejected gracefully, not thrown
    assert server.record_judgment(kind="bogus", steer="x")["recorded"] is False
    assert server.list_judgments(kind="rebuild")["judgments"][0]["steer"].startswith("scrap")
    s = server.my_judgments()
    assert s["total"] == 1 and s["by_kind"] == {"rebuild": 1}
    assert s["recent"][0]["provenance"] == "in_moment"
