from ambient.engine import retrieval
from ambient.enrich import voice


def test_shell_ingest_and_retrieve(store, tmp_path):
    hist = tmp_path / ".zsh_history"
    hist.write_text(": 1700000000:0;git rebase the oauth branch onto main\n"
                    ": 1700000001:0;uv run pytest the retrieval module\n"
                    "cd\n")  # too short → skipped
    assert voice.ingest_shell(store, path=hist) == 2
    store.commit()
    refs = retrieval.retrieve(store, "oauth rebase")
    assert any("oauth" in r["text"] for r in refs)


def test_voice_dedup(store, tmp_path):
    hist = tmp_path / ".zsh_history"
    hist.write_text(": 1:0;build the retrieval layer carefully\n")
    voice.ingest_shell(store, path=hist)
    voice.ingest_shell(store, path=hist)        # re-ingest → idempotent
    store.commit()
    n = store.execute("SELECT COUNT(*) n FROM voice WHERE source='shell'").fetchone()["n"]
    assert n == 1


def test_docs_ingest_and_retrieve(store, tmp_path):
    (tmp_path / "memo.md").write_text(
        "# CVC thesis\nWe believe corporate VC is more resilient than traditional VC.")
    assert voice.ingest_docs(store, dirs=[tmp_path]) == 1
    store.commit()
    assert retrieval.retrieve(store, "corporate VC resilient")
