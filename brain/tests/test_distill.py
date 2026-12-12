"""Distillation capture: log big-model / Claude outputs as (task -> output) teacher
pairs, export them in the training corpus, and convert them for the LoRA."""

import json

from ambient.store import distill


def test_record_dedups_on_task_source(store):
    assert distill.record(store, "draft CRM note for Acme", "Acme is great.", "claude") == 1
    store.commit()
    # same task+source → ignored (keep first); count stays 1
    distill.record(store, "draft CRM note for Acme", "different text", "claude")
    store.commit()
    rows = distill.all_pairs(store)
    assert len(rows) == 1
    assert rows[0]["task"] == "draft CRM note for Acme"
    assert rows[0]["output"] == "Acme is great."


def test_record_rejects_empty(store):
    assert distill.record(store, "", "x", "claude") == 0
    assert distill.record(store, "task", "  ", "claude") == 0


def test_export_training_includes_distill(store, tmp_path):
    distill.record(store, "summarize the day", "Good morning recap.", "big_model")
    store.commit()
    from ambient.engine import learn
    out = tmp_path / "corpus.jsonl"
    learn.export_training(store, out)
    kinds = [json.loads(line)["kind"] for line in out.read_text().splitlines()]
    assert "distill" in kinds


def _load_prepare():
    # prepare.py lives in ../train (not on the brain path) — load it by file path.
    import importlib.util
    from pathlib import Path
    p = Path(__file__).resolve().parents[2] / "train" / "prepare.py"
    spec = importlib.util.spec_from_file_location("ambient_prepare", p)
    prepare = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prepare)
    return prepare


def test_prepare_converts_distill_kind():
    prepare = _load_prepare()
    ex = prepare.to_example({"kind": "distill",
                             "input": {"task": "draft a note"},
                             "label": {"output": "Here is the note."}})
    assert ex is not None
    assert "draft a note" in ex["prompt"]
    assert ex["completion"].strip() == "Here is the note."


def test_prepare_upweights_and_protects_distill(tmp_path, monkeypatch):
    import json as _json
    import sys as _sys
    prepare = _load_prepare()
    src = tmp_path / "corpus.jsonl"
    lines = []
    for i in range(20):  # plenty of classification examples to split
        lines.append(_json.dumps({"kind": "session",
                                   "input": {"app": "Term", "context": f"c{i}",
                                             "weekday": 1, "hour": 9},
                                   "label": {"action": f"act {i}"}}))
    lines.append(_json.dumps({"kind": "distill",
                              "input": {"task": "draft the thing"},
                              "label": {"output": "MARKER_DISTILL_OUTPUT"}}))
    src.write_text("\n".join(lines))
    outdir = tmp_path / "data"
    monkeypatch.setattr(_sys, "argv", ["prepare.py", str(src), str(outdir)])
    assert prepare.main() == 0
    train = (outdir / "train.jsonl").read_text()
    valid = (outdir / "valid.jsonl").read_text()
    test = (outdir / "test.jsonl").read_text()
    # Upweighted into train DISTILL_WEIGHT times, never siphoned to valid/test.
    assert train.count("MARKER_DISTILL_OUTPUT") == prepare.DISTILL_WEIGHT
    assert "MARKER_DISTILL_OUTPUT" not in valid
    assert "MARKER_DISTILL_OUTPUT" not in test
