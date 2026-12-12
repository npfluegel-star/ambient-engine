"""Microsoft 365 (Outlook) calendar poller — READ-ONLY (Calendars.Read).

Auth uses MSAL public-client + PKCE (no client secret). The token cache lives in
the Keychain; the app's client/tenant ids live in `<dataDir>/ms_app.json`.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

import httpx

from ambient.config import paths
from ambient.enrich import tokens
from ambient.enrich.timeutil import to_utc_z
from ambient.store import entities, enrichments
from ambient.store.queries import iso_z, utc_now

GRAPH = "https://graph.microsoft.com/v1.0"
SCOPES = ["Calendars.Read"]
_CACHE_KEY = "ms_cache"


def map_event(ev: dict) -> dict:
    """Graph event -> enrichment record (pure; unit-tested)."""
    start = ev.get("start") or {}
    end = ev.get("end") or {}
    return {
        "id": f"ms:{ev.get('id')}",
        "source": "ms",
        "kind": "calendar_event",
        "title": ev.get("subject"),
        "start": to_utc_z(start.get("dateTime")),
        "end": to_utc_z(end.get("dateTime")),
        "attendees": [
            a["emailAddress"]["address"]
            for a in ev.get("attendees", [])
            if a.get("emailAddress", {}).get("address")
        ],
        "organizer": (ev.get("organizer") or {}).get("emailAddress", {}).get("address"),
        "location": (ev.get("location") or {}).get("displayName"),
        "body_preview": ev.get("bodyPreview"),
    }


def _app_config() -> dict | None:
    try:
        return json.loads((paths().data_dir / "ms_app.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def configured() -> bool:
    return _app_config() is not None and tokens.load(_CACHE_KEY) is not None


def _build_app(cfg: dict):
    import msal

    cache = msal.SerializableTokenCache()
    raw = tokens.load(_CACHE_KEY)
    if raw:
        cache.deserialize(raw)
    app = msal.PublicClientApplication(
        cfg["client_id"],
        authority=f"https://login.microsoftonline.com/{cfg['tenant']}",
        token_cache=cache,
    )
    return app, cache


def authenticate(client_id: str, tenant: str) -> None:
    """Interactive browser auth; persists app config + token cache."""
    cfg = {"client_id": client_id, "tenant": tenant}
    app, cache = _build_app(cfg)
    result = app.acquire_token_interactive(SCOPES)
    if "access_token" not in result:
        raise RuntimeError(result.get("error_description", "auth failed"))
    (paths().data_dir / "ms_app.json").write_text(json.dumps(cfg))
    tokens.save(_CACHE_KEY, cache.serialize())


def _access_token() -> str | None:
    cfg = _app_config()
    if not cfg:
        return None
    app, cache = _build_app(cfg)
    accounts = app.get_accounts()
    if not accounts:
        return None
    result = app.acquire_token_silent(SCOPES, account=accounts[0])
    if cache.has_state_changed:
        tokens.save(_CACHE_KEY, cache.serialize())
    return (result or {}).get("access_token")


def poll(conn: sqlite3.Connection, days_back: int = 1, days_ahead: int = 2) -> int:
    """Pull recent+upcoming events into `enrichments`. 0 if not configured."""
    tok = _access_token()
    if not tok:
        return 0
    now = utc_now()
    params = {
        "startDateTime": iso_z(now - timedelta(days=days_back)),
        "endDateTime": iso_z(now + timedelta(days=days_ahead)),
        "$top": "50",
        "$orderby": "start/dateTime",
    }
    headers = {"Authorization": f"Bearer {tok}",
               "Prefer": 'outlook.timezone="UTC"'}
    r = httpx.get(f"{GRAPH}/me/calendarView", params=params, headers=headers, timeout=20)
    r.raise_for_status()
    aliases = entities.all_aliases(conn)
    n = 0
    for ev in r.json().get("value", []):
        rec = map_event(ev)
        rec["entity_id"] = entities.find_by_text(conn, rec.get("title") or "", aliases)
        enrichments.upsert(conn, rec)
        n += 1
    return n
