"""Twin eval: win-rate tally, storage in meta, and the promotion gate."""

from ambient.engine import twineval


def test_tally_win_rate_excludes_ties():
    t = twineval._tally(["twin", "twin", "big", "tie"])
    assert t["wins"] == 2 and t["losses"] == 1 and t["ties"] == 1
    assert t["win_rate"] == round(2 / 3, 3)          # ties out of the denominator


def test_tally_empty_is_zero():
    assert twineval._tally([])["win_rate"] == 0.0


def test_not_promoted_without_eval(store):
    assert twineval.is_promoted(store) is False


def test_run_stores_winrate_and_promotes(store, monkeypatch):
    from ambient.llm import ollama_client, twin_client
    monkeypatch.setattr(twin_client, "generate", lambda *a, **k: "twin out")
    monkeypatch.setattr(ollama_client, "reason", lambda *a, **k: "big out")
    monkeypatch.setattr(twineval, "_judge", lambda *a, **k: "twin")
    s = twineval.run(store, tasks=["t1", "t2", "t3"])
    assert s["win_rate"] == 1.0 and s["n"] == 3
    assert twineval.is_promoted(store) is True       # gate now open
    assert twineval.get_eval(store)["win_rate"] == 1.0


def test_run_skips_when_a_backend_is_down(store, monkeypatch):
    from ambient.llm import ollama_client, twin_client
    monkeypatch.setattr(twin_client, "generate", lambda *a, **k: None)  # twin down
    monkeypatch.setattr(ollama_client, "reason", lambda *a, **k: "big out")
    s = twineval.run(store, tasks=["t1", "t2"])
    assert s["n"] == 0 and s["win_rate"] == 0.0
