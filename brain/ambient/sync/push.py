"""Push the curated feed to the Railway dashboard (opt-in, token in Keychain)."""

from __future__ import annotations

import sqlite3

import httpx

from ambient.config import Settings
from ambient.enrich import tokens
from ambient.sync.feed import build_feed

TOKEN_ACCOUNT = "sync_token"


def configured() -> bool:
    s = Settings.load()
    return s.sync_enabled and bool(s.sync_url) and bool(_token())


def _token() -> str | None:
    try:
        return tokens.load(TOKEN_ACCOUNT)
    except ImportError:
        return None


def push(conn: sqlite3.Connection) -> dict:
    s = Settings.load()
    if not (s.sync_enabled and s.sync_url):
        return {"pushed": False, "reason": "disabled"}
    token = _token()
    if not token:
        return {"pushed": False, "reason": "no token"}
    feed = build_feed(conn)
    try:
        r = httpx.post(
            s.sync_url.rstrip("/") + "/ingest",
            json=feed,
            headers={"Authorization": f"Bearer {token}"},
            timeout=15,
        )
        r.raise_for_status()
        return {"pushed": True, "meetings": len(feed["meetings"]),
                "catches": len(feed["catches"])}
    except (httpx.HTTPError, OSError) as e:
        return {"pushed": False, "reason": str(e)}
