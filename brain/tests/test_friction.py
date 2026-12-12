"""Friction-observer — automatability ranking (noise filtered), store verdicts, scan on a fixture."""

import json

import pytest

from ambient.engine import friction
from ambient.store import friction as fstore


# --- the ranking heuristics (the probe's design lesson) ---------------------

def test_seq_automatability_filters_noise_keeps_signal():
    assert friction._seq_automatability(("source", "python3")) == 1.0     # setup workflow → the venv dance
    assert friction._seq_automatability(("npm", "git")) == 0.6            # distinct workflow, no setup
    # rule 1 — shell glue is never friction, on EITHER side of the pair (`cd` is an artifact of the
    # stateless Bash tool, not of how the user works)
    assert friction._seq_automatability(("cd", "cd", "cd")) == 0.0
    assert friction._seq_automatability(("cd", "python3")) == 0.0
    assert friction._seq_automatability(("python3", "cd")) == 0.0
    assert friction._seq_automatability(("cd", "cd", "python3")) == 0.0
    assert friction._seq_automatability(("ls", "grep")) == 0.0
    # rule 2 — X -> X is iteration, NEVER friction. This is what the docs always promised, and it now
    # includes `source -> source`: a bare repeated head doesn't even name a buildable tool.
    assert friction._seq_automatability(("source", "source")) == 0.0
    assert friction._seq_automatability(("source", "source", "source")) == 0.0
    assert friction._seq_automatability(("node", "node")) == 0.0
    assert friction._seq_automatability(("grep", "grep", "grep")) == 0.0
    assert friction._seq_automatability(("git", "git")) == 0.0


def test_head_skips_assignments_wrappers_and_junk():
    assert friction._head("grep -n foo bar.py") == "grep"
    # a QUOTED assignment value with a space used to leak 'Support/Ambient/ambient.sqlite";' in as a head
    assert friction._head('DB="$HOME/Library/Application Support/x.sqlite"; sqlite3 "$DB"') == "sqlite3"
    assert friction._head("FOO=1 BAR=2 pytest -q") == "pytest"
    assert friction._head("sudo env time python3 x.py") == "python3"
    assert friction._head("") == ""


def test_collapse_orderings_keeps_one_candidate_per_workflow():
    """Rule 4 — grep->sed / sed->grep / grep->grep->sed are ONE friction seen three ways."""
    cands = [{"kind": "command_seq", "pattern_text": "grep -> sed", "score": 9.0},
             {"kind": "command_seq", "pattern_text": "sed -> grep", "score": 8.0},
             {"kind": "command_seq", "pattern_text": "grep -> grep -> sed", "score": 7.0},
             {"kind": "command_seq", "pattern_text": "python3 -> git", "score": 6.0},
             {"kind": "prompt_intent", "pattern_text": "run the tests", "score": 5.0}]
    kept = friction._collapse_orderings(cands)
    assert [c["pattern_text"] for c in kept] == ["grep -> sed", "python3 -> git", "run the tests"]


def test_intent_automatability_drops_continuation_and_paste():
    assert friction._intent_automatability("keep going") == 0.0
    assert friction._intent_automatability("continue") == 0.0
    assert friction._intent_automatability("image 1") == 0.0
    assert friction._intent_automatability("run the tests and commit") == 0.7


# --- the store ---------------------------------------------------------------

def _cand(sig="command_seq:source -> source", **kw):
    base = {"signature": sig, "kind": "command_seq", "pattern_text": "source -> source",
            "count": 25, "score": 25.0, "est_minutes": 4.0, "example": "source setup.sh",
            "suggested_fix": "a wrapper"}
    base.update(kw)
    return base


def test_upsert_dedups_and_refresh_preserves_verdict(store):
    fstore.upsert(store, _cand(count=10))
    fstore.record_verdict(store, "command_seq:source -> source", "want_it")
    fstore.upsert(store, _cand(count=25))                 # re-scan refreshes count
    store.commit()
    rows = fstore.list_graded(store)
    assert len(rows) == 1 and rows[0]["count"] == 25 and rows[0]["verdict"] == "want_it"


def test_list_open_sorts_by_score_and_excludes_graded(store):
    fstore.upsert(store, _cand(sig="a", score=2.0))
    fstore.upsert(store, _cand(sig="b", score=9.0))
    fstore.upsert(store, _cand(sig="c", score=5.0))
    fstore.record_verdict(store, "b", "no")
    store.commit()
    openq = fstore.list_open(store)
    assert [c["signature"] for c in openq] == ["c", "a"]  # b graded-out; sorted by SCORE desc


def test_prune_superseded_evicts_old_noise_but_never_a_graded_row(store):
    """A re-scan only refreshes signatures it still produces, so rows from the old noisier ranking would
    otherwise hold the top of /friction forever. The user's verdicts are data and must survive."""
    for pt in ("cd -> python3", "./x -> cd", "source -> source", "grep -> grep -> sed",
               'grep -> Support/Ambient/x.sqlite";'):
        fstore.upsert(store, _cand(sig=f"command_seq:{pt}", pattern_text=pt))
    fstore.upsert(store, _cand(sig="command_seq:source -> python3", pattern_text="source -> python3"))
    fstore.record_verdict(store, "command_seq:cd -> python3", "no")   # GRADED noise — the user's data
    store.commit()

    assert friction._prune_superseded(store) == 3      # the un-graded rows the rules now reject
    store.commit()
    left = {r["signature"] for r in store.execute(
        "SELECT signature FROM friction_candidates").fetchall()}
    assert "command_seq:source -> python3" in left     # still valid under the new rules
    assert "command_seq:cd -> python3" in left         # graded → never deleted
    assert "command_seq:source -> source" not in left  # X -> X, evicted
    assert "command_seq:./x -> cd" not in left         # shell glue, evicted
    assert 'command_seq:grep -> Support/Ambient/x.sqlite";' not in left   # junk head, evicted
    # `grep -> grep -> sed` SURVIVES on purpose: it is a legitimate workflow, merely out-ranked by
    # `grep -> sed` under rule 4. Rule 4 is a ranking-time collapse, not a validity rule, and the prune
    # deliberately applies only what is decidable from the stored pattern alone.
    assert "command_seq:grep -> grep -> sed" in left


def test_collapse_stored_dedups_order_variants_and_respects_a_verdict(store):
    """Rule 4 applied to the persisted queue: order-variants left by the old ranking are never re-emitted,
    so without this they'd sit in /friction next to their own survivor."""
    for pt, sc in (("grep -> sed", 9.0), ("sed -> grep", 8.0), ("grep -> grep -> sed", 7.0),
                   ("python3 -> git", 6.0)):
        fstore.upsert(store, _cand(sig=f"command_seq:{pt}", pattern_text=pt, score=sc))
    store.commit()
    assert friction._collapse_stored(store) == 2       # the two losing {grep,sed} variants
    store.commit()
    left = {r["signature"] for r in store.execute("SELECT signature FROM friction_candidates").fetchall()}
    assert left == {"command_seq:grep -> sed", "command_seq:python3 -> git"}

    # a GRADED row wins its set even with a lower score — the user already ruled on that workflow
    fstore.upsert(store, _cand(sig="command_seq:sed -> grep", pattern_text="sed -> grep", score=1.0))
    fstore.record_verdict(store, "command_seq:sed -> grep", "no")
    store.commit()
    assert friction._collapse_stored(store) == 1
    store.commit()
    left = {r["signature"] for r in store.execute("SELECT signature FROM friction_candidates").fetchall()}
    assert "command_seq:sed -> grep" in left and "command_seq:grep -> sed" not in left


def test_verdict_validation_and_want_rate(store):
    fstore.upsert(store, _cand(sig="x"))
    fstore.upsert(store, _cand(sig="y"))
    fstore.record_verdict(store, "x", "want_it")
    fstore.record_verdict(store, "y", "no")
    store.commit()
    assert fstore.summary(store)["want_rate"] == 0.5
    with pytest.raises(ValueError):
        fstore.record_verdict(store, "x", "maybe")


# --- scan on a fixture transcript -------------------------------------------

def _write_transcript(path, entries):
    with path.open("w", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e) + "\n")


def _bash(cmd):
    return {"type": "assistant", "message": {"role": "assistant",
            "content": [{"type": "tool_use", "name": "Bash", "input": {"command": cmd}}]}}


def _user(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def _noisy_session():
    entries = []
    # a real repeated workflow: source -> python3, 6 times (the venv dance)
    for _ in range(6):
        entries += [_bash("source deploy/setup-sqlcipher.sh"), _bash("python3 -m pytest")]
    # noise: cd spam, interleaved the way the stateless Bash tool really produces it
    for _ in range(6):
        entries += [_bash("cd /some/dir"), _bash("cd /other/dir")]
    # noise: node iteration (same non-setup command repeated — the evaluator's case)
    for _ in range(8):
        entries += [_bash("node build.js")]
    # noise: the `source` dance as a BARE repeat — X -> X, which is not a buildable tool
    for _ in range(8):
        entries += [_bash("source a.sh"), _bash("source b.sh")]
    # noise: continuation prompts
    for _ in range(6):
        entries.append(_user("keep going"))
    return entries


def test_scan_surfaces_signal_filters_noise(store, tmp_path, monkeypatch):
    # TWO sessions — friction is a HABIT, so a pattern must recur across distinct sessions (rule 3)
    _write_transcript(tmp_path / "sess1.jsonl", _noisy_session())
    _write_transcript(tmp_path / "sess2.jsonl", _noisy_session())
    monkeypatch.setattr(friction.cc, "PROJECTS", tmp_path)

    cands = friction.scan(store, limit_files=10, min_count=4, top=20)
    sigs = {c["signature"] for c in cands}
    # the real automatable workflow surfaces...
    assert any("source -> python3" in s or "python3 -> source" in s for s in sigs)
    # ...and the noise does not
    assert not any("keep going" in s for s in sigs)
    # rule 1: NOTHING containing shell glue can surface at all, on either side of the pair
    assert not any("cd" in c["pattern_text"].split(" -> ") for c in cands)
    assert not any("ls" in c["pattern_text"].split(" -> ") for c in cands)
    # rule 2: no X -> X pair survives, INCLUDING source -> source
    for c in cands:
        heads = c["pattern_text"].split(" -> ")
        if c["kind"] == "command_seq":
            assert len(set(heads)) > 1, f"X -> X leaked through: {c['pattern_text']}"
    # persisted to the store
    assert fstore.summary(store)["total"] >= 1


def test_scan_requires_the_pattern_to_recur_across_distinct_sessions(store, tmp_path, monkeypatch):
    """Rule 3 — a pattern hammered inside ONE session is that task, not standing friction."""
    one = []
    for _ in range(12):                      # 12x in a single session: high count, single session
        one += [_bash("source venv/bin/activate"), _bash("pytest -q")]
    _write_transcript(tmp_path / "only.jsonl", one)
    monkeypatch.setattr(friction.cc, "PROJECTS", tmp_path)

    assert friction.scan(store, limit_files=10, min_count=4, top=20) == []
    # ...and with the habit test relaxed to 1 session, the same data DOES surface — proving the
    # single-session filter (not some other rule) is what suppressed it.
    relaxed = friction.scan(store, limit_files=10, min_count=4, top=20, min_sessions=1)
    assert any("source -> pytest" in c["signature"] for c in relaxed)
