"""Run all configured connector pollers. Each is isolated: one failing (e.g. a
token needing reconnect) never blocks the others or the brain loop.
"""

from __future__ import annotations

import sqlite3

from ambient.enrich import google_cal, ms_graph

_PROVIDERS = {"ms": ms_graph, "google": google_cal}


def status() -> dict:
    return {name: mod.configured() for name, mod in _PROVIDERS.items()}


def any_configured() -> bool:
    return any(status().values())


def poll_all(conn: sqlite3.Connection) -> dict:
    out: dict = {}
    for name, mod in _PROVIDERS.items():
        if not mod.configured():
            out[name] = None
            continue
        try:
            out[name] = mod.poll(conn)
        except Exception as e:  # noqa: BLE001 — isolate connector failures
            out[name] = f"error: {e}"
    return out
