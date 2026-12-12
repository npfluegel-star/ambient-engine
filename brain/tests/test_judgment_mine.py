"""Judgment mining: deterministic classification + candidate extraction + dedup vs in_moment."""

import json

from ambient.judgment import mine
from ambient.store import judgments


def test_classify_priority():
    assert mine.classify("no, rebuild the parser from scratch") == "rebuild"   # rebuild beats correction
    assert mine.classify("that gradient is total AI slop, fix the palette") == "taste"  # slop → taste
    assert mine.classify("scrap this and redo it from scratch") == "rebuild"   # explicit rebuild lexicon
    assert mine.classify("this looks too generic and templated") == "taste"
    assert mine.classify("no, use the existing util instead") == "correction"
    assert mine.classify("actually let's go the other way") == "correction"
    assert mine.classify("add a dark mode toggle to the header") is None       # a normal build ask
    assert mine.classify("ok") is None                                          # too short


def _write_jsonl(path, prompts, cwd="/proj/acme"):
    lines = [{"type": "user", "cwd": cwd, "message": {"content": prompts[0]}}]
    for p in prompts[1:]:
        lines.append({"type": "user", "message": {"content": p}})
    for _ in range(20):  # clear the min-lines gate
        lines.append({"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}})
    path.write_text("\n".join(json.dumps(o) for o in lines))


def test_mine_extracts_candidates_skips_first_prompt(tmp_path):
    proj = tmp_path / "projects" / "p"
    proj.mkdir(parents=True)
    _write_jsonl(proj / "s1.jsonl", [
        "no, don't start here — build the parser first",   # FIRST prompt: skipped (opening, not a redirect)
        "actually, use the streaming approach instead",     # correction
        "no, rebuild this whole module from scratch",       # rebuild
        "add a config flag",                                 # normal → None
    ])
    cands = mine.mine(projects=tmp_path / "projects", min_lines=1)
    kinds = sorted(c["kind"] for c in cands)
    assert kinds == ["correction", "rebuild"]
    assert all(c["provenance"] == "mined" and c["confidence"] < 1.0 for c in cands)
    assert cands[0]["project"] == "acme"


def test_propose_dedups_and_respects_in_moment(store, tmp_path, monkeypatch):
    proj = tmp_path / "projects" / "p"
    proj.mkdir(parents=True)
    _write_jsonl(proj / "s1.jsonl",
                 ["kick off", "no, rebuild the parser as a stream"])  # 1 rebuild candidate
    projects = tmp_path / "projects"

    n1 = mine.propose(store, projects=projects, min_lines=1)
    assert n1 == 1
    # re-mining dedups → 0 new
    assert mine.propose(store, projects=projects, min_lines=1) == 0
    assert judgments.summary(store)["total"] == 1

    # a mined candidate must NOT double a moment already captured in_moment (same dedup_key)
    store.execute("DELETE FROM judgments")
    store.commit()
    sid = "s1"
    judgments.insert(store, {"kind": "rebuild", "steer": "no, rebuild the parser as a stream",
                             "session_id": sid, "provenance": "in_moment"})
    # mining the same session/steer → deduped against the in_moment row
    before = judgments.summary(store)["total"]
    mine.propose(store, projects=projects, min_lines=1)
    assert judgments.summary(store)["total"] == before  # no double
    assert judgments.list(store)[0]["provenance"] == "in_moment"  # in_moment wins
