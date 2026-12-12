"""Google Calendar poller — READ-ONLY (calendar.readonly).

Auth uses an installed-app loopback flow from a client secrets JSON at
`<dataDir>/google_client.json`. Credentials are stored in the Keychain.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

from ambient.config import paths
from ambient.enrich import tokens
from ambient.enrich.timeutil import to_utc_z
from ambient.store import entities, enrichments
from ambient.store.queries import iso_z, utc_now

SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]
_CREDS_KEY = "google_creds"


def map_event(ev: dict) -> dict:
    """Google event -> enrichment record (pure; unit-tested)."""
    start = ev.get("start") or {}
    end = ev.get("end") or {}
    return {
        "id": f"google:{ev.get('id')}",
        "source": "google",
        "kind": "calendar_event",
        "title": ev.get("summary"),
        "start": to_utc_z(start.get("dateTime") or start.get("date")),
        "end": to_utc_z(end.get("dateTime") or end.get("date")),
        "attendees": [a["email"] for a in ev.get("attendees", []) if a.get("email")],
        "organizer": (ev.get("organizer") or {}).get("email"),
        "location": ev.get("location"),
        "body_preview": (ev.get("description") or "")[:300] or None,
    }


def _client_secret_path():
    return paths().data_dir / "google_client.json"


def configured() -> bool:
    return _client_secret_path().exists() and tokens.load(_CREDS_KEY) is not None


def authenticate() -> None:
    """Browser loopback auth; persists credentials to the Keychain."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    path = _client_secret_path()
    if not path.exists():
        raise RuntimeError(f"missing {path} (download an OAuth Desktop client JSON)")
    flow = InstalledAppFlow.from_client_secrets_file(str(path), SCOPES)
    creds = flow.run_local_server(port=0)
    tokens.save(_CREDS_KEY, creds.to_json())


def _credentials():
    from google.oauth2.credentials import Credentials

    raw = tokens.load(_CREDS_KEY)
    if not raw:
        return None
    creds = Credentials.from_authorized_user_info(json.loads(raw), SCOPES)
    if creds and creds.expired and creds.refresh_token:
        from google.auth.transport.requests import Request

        creds.refresh(Request())
        tokens.save(_CREDS_KEY, creds.to_json())
    return creds


def poll(conn: sqlite3.Connection, days_back: int = 1, days_ahead: int = 2) -> int:
    creds = _credentials()
    if not creds:
        return 0
    from googleapiclient.discovery import build

    now = utc_now()
    service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    result = service.events().list(
        calendarId="primary",
        timeMin=iso_z(now - timedelta(days=days_back)),
        timeMax=iso_z(now + timedelta(days=days_ahead)),
        singleEvents=True, orderBy="startTime", maxResults=50,
    ).execute()
    aliases = entities.all_aliases(conn)
    n = 0
    for ev in result.get("items", []):
        rec = map_event(ev)
        rec["entity_id"] = entities.find_by_text(conn, rec.get("title") or "", aliases)
        enrichments.upsert(conn, rec)
        n += 1
    return n
