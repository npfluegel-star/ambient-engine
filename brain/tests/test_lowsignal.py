from ambient.engine import embed
from ambient.engine.lowsignal import is_low_signal_ocr
from ambient.engine.sessions import _sample_text
from ambient.ingest.normalize import normalize
from ambient.llm import ollama_client
from ambient.store import events
from ambient.store.queries import iso_z, utc_now


def test_is_low_signal_ocr():
    assert is_low_signal_ocr("com.apple.Terminal", "screen_ocr") is True
    assert is_low_signal_ocr("com.googlecode.iterm2", "screen_ocr") is True
    # typed commands into a terminal are signal, not noise
    assert is_low_signal_ocr("com.apple.Terminal", "keystroke") is False
    assert is_low_signal_ocr("com.google.Chrome", "screen_ocr") is False
    assert is_low_signal_ocr(None, "screen_ocr") is False


def test_sample_text_drops_terminal_scrollback():
    term = {"app": "com.apple.Terminal", "type": "screen_ocr",
            "window_title": "ambient — node · claude", "text": "npm run build\nERROR x1000"}
    chrome = {"app": "com.google.Chrome", "type": "screen_ocr",
              "window_title": "GitHub", "text": "PR #42 diff"}
    out = _sample_text([term, chrome])
    assert "ambient — node · claude" in out      # terminal TITLE kept
    assert "npm run build" not in out            # terminal scrollback dropped
    assert "PR #42 diff" in out                  # non-terminal text kept


def test_embed_skips_terminal_ocr(store, monkeypatch):
    monkeypatch.setattr(embed, "_vec_ready", lambda conn: True)
    monkeypatch.setattr(ollama_client, "available", lambda: True)
    seen: list[str] = []
    monkeypatch.setattr(ollama_client, "embed", lambda t: seen.append(t) or [0.1] * 768)

    events.insert_event(store, normalize({
        "id": "0190a1b2-c3d4-7e5f-8a9b-000000000901",
        "ts": iso_z(utc_now()), "type": "screen_ocr",
        "app": "com.apple.Terminal", "app_name": "Terminal",
        "window_title": "ambient — claude", "text": "build log spam " * 50}))

    n = embed.embed_pending(store)
    assert n == 0                                # nothing vector-embedded
    assert seen == []                            # embed() never called for terminal OCR
    # ...but it's marked embedded so it isn't rescanned forever
    assert store.execute("SELECT embedded FROM events").fetchone()["embedded"] == 1
