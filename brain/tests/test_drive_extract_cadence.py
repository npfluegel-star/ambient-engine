"""Phase 1 — drive-extract on a daemon cadence: the gate-loop closure, end-to-end + budget/flag config.

The daemon `while` loop can't be unit-tested directly, so this asserts what the cadence wire buys: (1) the Settings
flag + per-tick file budget load with real clamping floors, (2) `has_flag` catches BOTH live gate surfaces (the Stop
hook's '⚠ … redline this' and the redline_context MCP's '⚠ … push back on this') so real fires aren't silently mined
as flagged=0, (3) the miner `judgment.extract` END-TO-END propagates the flag into a `source='qwen'` episode, and
(4) `redline.gate_eval` then accrues real precision/recall (it returned None / 0-fired before, because extract had no
daemon caller). Model-free — extract runs with enrich=False (no Ollama).
"""

import json

from ambient.config import Paths, Settings
from ambient.engine import redline
from ambient.judgment import extract as dx
from ambient.store import episodes


def test_drive_extract_settings_defaults():
    s = Settings.load()
    assert s.drive_extract is True                     # internal-only corpus miner — on by default to close the loop
    assert s.drive_extract_interval >= 300 and s.drive_extract_files >= 1


def test_drive_extract_interval_and_files_floors_clamp_raw_input(tmp_path, monkeypatch):
    """Sub-floor raw config values are clamped on load (not tautological — feeds real out-of-range input)."""
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    p = Paths(tmp_path).ensure()
    p.config_path.write_text(json.dumps({"drive_extract_interval": 5, "drive_extract_files": 0}))
    s = Settings.load(p)
    assert s.drive_extract_interval == 300             # clamped up from 5
    assert s.drive_extract_files == 1                  # clamped up from 0


def test_has_flag_catches_both_gate_surfaces():
    assert episodes.has_flag("⚠ the user — you might redline this: half-measure") is True      # Stop-hook wording
    assert episodes.has_flag("⚠ the user — you might push back on this: AI slop") is True       # redline_context wording
    assert episodes.has_flag("⚠ warning, unrelated to the gate") is False                   # ⚠ but neither phrase
    assert episodes.has_flag("push back on this without the symbol") is False               # phrase but no ⚠


def test_extract_end_to_end_propagates_the_gate_flag(store, tmp_path, monkeypatch):
    """A real transcript whose assistant turn FIRED the gate → extract writes a qwen episode with flagged=1."""
    proj = tmp_path / "projects"
    proj.mkdir()
    lines = [
        {"type": "assistant", "timestamp": "2026-07-16T00:00:00Z",
         "message": {"content": [{"type": "text",
                    "text": "⚠ you might redline this: this whole approach is over-engineered."}]}},
        {"type": "user", "timestamp": "2026-07-16T00:00:05Z",
         "message": {"role": "user",
                    "content": "yeah rip that out, the whole approach is too complex, rebuild it simpler"}},
    ]
    (proj / "sess1.jsonl").write_text("\n".join(json.dumps(x) for x in lines))
    monkeypatch.setattr(dx.cc, "PROJECTS", proj)

    res = dx.extract(store, limit_files=8, enrich=False)   # enrich=False → deterministic, no Ollama
    assert res["written"] >= 1
    qwen = [r for r in episodes.all_episodes(store) if r["source"] == "qwen"]
    assert any(r["flagged"] == 1 for r in qwen), "the ⚠…redline fire must propagate into the mined episode"


def test_gate_eval_closes_the_loop_once_fires_are_mined(store):
    """0 fired = un-exercised; after a TP (fired + the user intervened) and an FP (fired + no intervention), gate_eval
    yields real precision — the loop measures itself, which it could not before (returned None)."""
    assert redline.gate_eval(store)["gate_fired"] == 0
    episodes.record(store, {                                # true positive
        "session_id": "s3", "ts": "2026-07-16T00:02:00Z", "source": "claude",
        "prior_action": "⚠ you might redline this: half-measure.", "user_action": "rebuild it properly",
        "action_class": "rebuild"})
    episodes.record(store, {                                # false positive: fired, the user just continued
        "session_id": "s4", "ts": "2026-07-16T00:03:00Z", "source": "claude",
        "prior_action": "⚠ you might redline this: possible slop.", "user_action": "looks good, continue",
        "action_class": "continue"})
    ev = redline.gate_eval(store)
    assert ev["gate_fired"] == 2 and ev["tp"] == 1 and ev["fp"] == 1 and ev["precision"] == 0.5
