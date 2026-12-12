import json

from ambient.engine import prompts
from ambient.enrich import claude_code


def test_features():
    f = prompts.features("Fix the bug in `server.py` only, don't touch tests")
    assert f["imperative"] and f["names_target"] and f["has_constraint"]
    assert prompts.features("what is going on here?")["is_question"]


def test_correction_and_scaffold_filters():
    assert claude_code._is_correction("no, that's wrong")
    assert claude_code._is_correction("undo that")
    assert not claude_code._is_correction("Add a new endpoint to the server module")
    assert not claude_code._is_real_prompt("<system-reminder>x</system-reminder>")
    assert not claude_code._is_real_prompt("Base directory for this skill: /x")
    assert claude_code._is_real_prompt("Build the prompt intelligence layer")


def _interleaved(d, sid, cwd):
    L = []

    def user(txt):
        L.append({"type": "user", "timestamp": "2026-06-26T10:00:00Z", "cwd": cwd,
                  "message": {"role": "user", "content": txt}})

    def tool(name):
        L.append({"type": "assistant", "timestamp": "2026-06-26T10:00:01Z", "cwd": cwd,
                  "message": {"role": "assistant", "content": [
                      {"type": "tool_use", "name": name, "input": {"file_path": "/x/a.py"}}]}})

    def tool_err():
        L.append({"type": "user", "timestamp": "2026-06-26T10:00:02Z", "cwd": cwd,
                  "message": {"role": "user", "content": [
                      {"type": "tool_result", "is_error": True}]}})

    user("Add the radar endpoint to server.py")   # p1: 2 edits, then corrected
    tool("Edit"); tool("Edit")
    user("no, revert that")                        # p2: corrects p1; hits an error
    tool("Bash"); tool_err()
    user("Actually just delete it")                # p3: corrects p2
    (d / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in L))


def test_parse_per_prompt_outcomes(store, tmp_path, monkeypatch):
    proj = tmp_path / "-x"
    proj.mkdir()
    _interleaved(proj, "s1", "/x")
    monkeypatch.setattr(claude_code, "PROJECTS", tmp_path)
    claude_code.ingest(store)
    store.commit()
    rows = [dict(r) for r in store.execute(
        "SELECT text, edits_after, commands_after, errors_after, corrected "
        "FROM code_prompts ORDER BY id")]
    assert len(rows) == 3
    p1, p2, _ = rows
    assert p1["edits_after"] == 2 and p1["corrected"] == 1
    assert p2["commands_after"] == 1 and p2["errors_after"] == 1 and p2["corrected"] == 1
    assert prompts._effective(p1) is False          # corrected → not effective


def _seed_prompts(store):
    for i in range(10):
        store.execute("INSERT INTO code_prompts (text, edits_after, commands_after, "
                      "errors_after, corrected) VALUES (?,3,1,0,0)",
                      (f"Update `mod{i}.py` to add the handler function",))
    for i in range(10):
        store.execute("INSERT INTO code_prompts (text, edits_after, commands_after, "
                      "errors_after, corrected) VALUES (?,0,4,0,1)",
                      (f"fix it please now {i}",))
    store.commit()


def test_what_works_and_best(store):
    _seed_prompts(store)
    ww = prompts.what_works(store, min_samples=3)
    assert ww["n"] == 20 and ww["patterns"]
    nt = [p for p in ww["patterns"] if p["pattern"] == "names_target=True"]
    assert nt and nt[0]["lift"] > 0                 # naming a file lifts effectiveness
    best = prompts.best_prompts(store)
    assert best and all(b["edits_after"] >= 1 for b in best)


def test_improve_offline_returns_tips(store):
    _seed_prompts(store)
    out = prompts.improve(store, "fix it")
    assert out["improved"] or out.get("tips")       # Ollama offline → tips fallback


def test_coach_optimizes_substantive_skips_acks(store):
    _seed_prompts(store)
    # always-on: substantive prompts get the optimizer directive...
    out = prompts.coach(store, "fix the thing thats broken in the dashboard")
    assert out["message"] and "Optimized" in out["message"]
    assert prompts.coach(store, "Add a retry to `server.py`, only on 5xx")["message"]
    # ...but acks / slash-commands / questions+discussion are skipped
    assert prompts.coach(store, "yes")["message"] is None
    assert prompts.coach(store, "/clear now please")["message"] is None
    assert prompts.coach(store, "should we move everything to terminal?")["message"] is None
    assert prompts.coach(store, "is there any downside to the terminal")["message"] is None
