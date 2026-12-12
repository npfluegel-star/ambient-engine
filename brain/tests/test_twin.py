from ambient.engine import prompts
from ambient.llm import ollama_client, twin_client
from ambient.store import catches
from ambient.store.queries import iso_z, utc_now


def _catch(store, cid, key):
    return catches.insert(store, {"catch_id": cid, "trigger": "briefing",
        "headline": cid, "window": {"from": iso_z(utc_now()), "to": iso_z(utc_now())},
        "summary": "x"}, None, key)


def test_predict_relevance_parsing(monkeypatch):
    monkeypatch.setattr(twin_client, "generate", lambda *a, **k: "useful")
    assert twin_client.predict_relevance("briefing", "x", "y") == 1.0
    monkeypatch.setattr(twin_client, "generate", lambda *a, **k: "not useful")
    assert twin_client.predict_relevance("briefing", "x", "y") == 0.0
    monkeypatch.setattr(twin_client, "generate", lambda *a, **k: None)  # twin down
    assert twin_client.predict_relevance("briefing", "x", "y") is None


def test_improve_falls_back_to_twin_then_tips(store, monkeypatch):
    # Not promoted (no eval in meta) → ollama first; ollama down in tests → twin fires.
    monkeypatch.setattr(twin_client, "generate", lambda *a, **k: "Refactor X in y.py")
    assert prompts.improve(store, "fix the thing")["by"] == "twin"
    # twin + ollama both down → rule tips, no crash
    monkeypatch.setattr(twin_client, "generate", lambda *a, **k: None)
    monkeypatch.setattr(ollama_client, "available", lambda *a, **k: False)
    monkeypatch.setattr(ollama_client, "generate", lambda *a, **k: None)
    out = prompts.improve(store, "fix it now please")
    assert out["improved"] is None and "tips" in out


def test_improve_runs_twin_first_when_promoted(store, monkeypatch):
    from ambient.engine import twineval
    monkeypatch.setattr(twineval, "is_promoted", lambda *a, **k: True)
    monkeypatch.setattr(twin_client, "generate", lambda *a, **k: "TWIN WINS")
    monkeypatch.setattr(ollama_client, "reason", lambda *a, **k: "ollama out")
    out = prompts.improve(store, "fix the thing")
    assert out["by"] == "twin" and out["improved"] == "TWIN WINS"


def test_insert_relevance_cold_start_is_neutral(store):
    _catch(store, "c1", "k:c1")
    store.commit()                                    # no resolved history → NULL
    assert store.execute("SELECT relevance FROM catches WHERE catch_id='c1'").fetchone()["relevance"] is None


def test_insert_relevance_uses_real_precision(store):
    for i in range(4):                                # 4 acted + 1 ignored = 0.8
        store.execute("INSERT INTO catches (catch_id,trigger,status,dedup_key,payload) "
                      "VALUES (?,?,?,?,?)", (f"a{i}", "briefing", "acted", f"d{i}", "{}"))
    store.execute("INSERT INTO catches (catch_id,trigger,status,dedup_key,payload) "
                  "VALUES ('ig','briefing','ignored','dig','{}')")
    store.commit()
    _catch(store, "new1", "k:new1")
    store.commit()
    rel = store.execute("SELECT relevance FROM catches WHERE catch_id='new1'").fetchone()
    assert rel["relevance"] == 0.8                    # data-grounded acted-rate


def test_list_ranks_by_relevance(store, monkeypatch):
    monkeypatch.setattr(twin_client, "predict_relevance", lambda *a, **k: None)
    for cid in ("low", "high", "mid"):
        _catch(store, cid, f"k:{cid}")
    store.execute("UPDATE catches SET relevance=0.0 WHERE catch_id='low'")
    store.execute("UPDATE catches SET relevance=1.0 WHERE catch_id='high'")
    store.commit()                                    # mid stays NULL → neutral 0.5
    order = [r["catch_id"] for r in catches.list_by_status(store, "new")]
    assert order.index("high") < order.index("mid") < order.index("low")
