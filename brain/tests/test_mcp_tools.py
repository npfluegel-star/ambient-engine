"""Exercise the MCP tool functions against a populated store."""

import json

from ambient.ingest.normalize import normalize
from ambient.mcp import server
from ambient.store import events
from ambient.store.queries import iso_z, utc_now


def _ev(i, app_name, title, app="com.x"):
    return normalize({
        "id": f"0190a1b2-c3d4-7e5f-8a9b-0000000000{i:02d}",
        "ts": iso_z(utc_now()),
        "type": "focus_switch",
        "app": app,
        "app_name": app_name,
        "window_title": title,
        "dwell_seconds": 5,
        "is_idle": False,
    })


def _seed(conn):
    events.insert_event(conn, _ev(1, "Outlook", "Acme Corp — Series A deck",
                                  "com.microsoft.Outlook"))
    events.insert_event(conn, _ev(2, "Slack", "general — Beta Inc",
                                  "com.tinyspeck.slackmacgap"))
    events.insert_event(conn, _ev(3, "Preview", "Acme financials.pdf",
                                  "com.apple.Preview"))


def test_current_focus(store):
    _seed(store)
    cf = server.current_focus()
    assert cf["app"] == "Preview"
    assert cf["window_title"] == "Acme financials.pdf"
    assert cf["is_idle"] is False


def test_whats_open(store):
    _seed(store)
    out = server.whats_open()
    apps = {a["app"] for a in out["apps"]}
    assert {"Outlook", "Slack", "Preview"} <= apps


def test_recall_recent_activity(store):
    _seed(store)
    out = server.recall_recent_activity(window_minutes=60)
    assert len(out["recent_segments"]) == 3
    assert "timeline" in out
    assert out["meetings_in_window"] == []  # no calendar enrichments yet


def test_search_history(store):
    _seed(store)
    hits = server.search_history("acme")["hits"]
    titles = {h["window_title"] for h in hits}
    assert "Acme Corp — Series A deck" in titles
    assert "Acme financials.pdf" in titles
    # Content-bearing FTS now yields real snippets.
    assert any(h["snippet"] and "[" in h["snippet"] for h in hits)


def test_context_for(store):
    _seed(store)
    ctx = server.context_for("Acme")
    assert len(ctx["recent_activity"]) == 2
    assert "Acme" in ctx["summary"]
    assert ctx["related_meetings"] == []


def test_get_catch_empty(store):
    assert server.get_catch() == {}


def test_mcp_access_is_audited(store):
    _seed(store)
    server.search_history("acme")
    server.context_for("Acme")
    rows = store.execute(
        "SELECT tool, summary FROM mcp_audit ORDER BY id").fetchall()
    tools = [r["tool"] for r in rows]
    assert "search_history" in tools and "context_for" in tools


def test_search_handles_garbage_query(store):
    _seed(store)
    # FTS special chars shouldn't raise.
    assert server.search_history('"((')["hits"] == []
