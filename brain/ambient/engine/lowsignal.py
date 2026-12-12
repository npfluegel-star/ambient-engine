"""Identify low-signal capture that should stay searchable (FTS + recall) but NOT
pollute the semantic layer (embeddings + session action-labels).

The main case is terminal scrollback: very high text volume, mostly streaming
build logs / agent output. The valuable terminal signal (which project/branch/
session) lives in the window title — carried by the focus_switch event — so we
drop only the terminal screen_ocr *body* from the smart layers.
"""

from __future__ import annotations

TERMINAL_BUNDLES = {
    "com.apple.Terminal",
    "com.googlecode.iterm2",     # iTerm2
    "dev.warp.Warp-Stable",
    "dev.warp.Warp",
    "net.kovidgoyal.kitty",
    "io.alacritty",
    "org.alacritty",
    "com.github.wez.wezterm",
    "com.mitchellh.ghostty",
    "co.zeit.hyper",
}


def is_terminal(app: str | None) -> bool:
    return app in TERMINAL_BUNDLES


def is_low_signal_ocr(app: str | None, ev_type: str | None) -> bool:
    """True for terminal screen OCR (streaming scrollback). Keystrokes into a
    terminal are typed commands = signal, so they are deliberately NOT low-signal.
    """
    return ev_type == "screen_ocr" and is_terminal(app)
