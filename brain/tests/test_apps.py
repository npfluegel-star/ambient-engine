"""Phase-3 applications: Corner-closure gap, self-mirror trends, portable preamble, conformance."""

import datetime

from ambient.corner.detectors import Session, ToolCall
from ambient.drive import gap, trends
from ambient.engine import twin
from ambient.mcp import server
from ambient.store import styles


def _sess(sid, tools, prompts=()):
    calls = []
    for i, (name, arg) in enumerate(tools, 1):
        inp = {"file_path": arg} if name in ("Edit", "Write") else (
            {"command": arg} if name == "Bash" else {})
        calls.append(ToolCall(name, inp, i))
    return Session(session_id=sid, path="x", tool_calls=calls, user_prompts=list(prompts))


def _accept(store, sig, principle="do the thing"):
    sid = styles.insert(store, {
        "signature": sig, "kind": "style", "source": "detector", "principle": principle,
        "frequency": 10, "applicable_n": 12, "consistency": 0.9, "effectiveness": None,
        "evidence": {"metrics": {"rung": 3}, "note": "n"}, "provenance": []})
    styles.grade(store, sid, "accept")
    store.commit()
    return sid


_GOOD = [("Edit", "m.py"), ("Bash", "pytest -q"), ("Bash", "git commit -m x")]
_MISS = [("Edit", "m.py"), ("Bash", "git commit -m x")]


def test_style_gaps(store):
    _accept(store, "style:verify-before-commit")
    gaps = gap.style_gaps(store, sessions=[_sess("g", _GOOD), _sess("g", _GOOD), _sess("m", _MISS)])
    assert len(gaps) == 1
    g = gaps[0]
    assert g["signature"] == "style:verify-before-commit"
    assert g["applicable_n"] == 3
    assert g["recent_consistency"] == round(2 / 3, 3)
    assert g["gap"] == round(1 - 2 / 3, 3)


def test_style_gaps_skips_non_detectable(store):
    _accept(store, "style:what_works:imperative-true")  # no per-session move
    assert gap.style_gaps(store, sessions=[]) == []


def test_style_trends_rising(store):
    _accept(store, "style:verify-before-commit")
    w1 = datetime.datetime(2026, 6, 1).timestamp()   # earlier ISO week, both misses
    w2 = datetime.datetime(2026, 6, 15).timestamp()  # later ISO week, both good
    timed = [(w1, _sess("m", _MISS)), (w1, _sess("m", _MISS)),
             (w2, _sess("g", _GOOD)), (w2, _sess("g", _GOOD))]
    tr = trends.style_trends(store, timed_sessions=timed)
    assert tr["verify-before-commit"]["direction"] == "rising"
    assert len(tr["verify-before-commit"]["series"]) == 2


def test_style_preamble(store):
    _accept(store, "style:verify-before-commit", principle="Run tests before committing code.")
    assert "Run tests before committing code." in twin.style_preamble(store)
    assert server.style_preamble()["preamble"]  # MCP tool, same tmp DB


def test_style_conformance_dormant(store):
    # no promoted model → unavailable, NOT a fabricated number
    assert server.style_conformance(source="detector", consistency=0.9)["available"] is False
