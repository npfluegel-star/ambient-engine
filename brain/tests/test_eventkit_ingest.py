import json

import pytest

from ambient.config import Paths
from ambient.ingest.tailer import SpoolTailer
from ambient.store import db, events
from ambient.store import queries as q


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    p = Paths(tmp_path).ensure()
    db.init(p)
    conn = db.connect(p)
    yield p, conn
    conn.close()


def _cal_line(uid="evt1", start="2026-06-24T17:00:00Z",
              end="2026-06-24T17:30:00Z", title="the user <> Alex"):
    return json.dumps({
        "id": f"eventkit:{uid}:{start}",
        "ts": "2026-06-24T16:00:00Z",
        "type": "calendar_event",
        "source": "eventkit",
        "title": title,
        "start": start,
        "end": end,
        "attendees": ["alex@x.com"],
        "organizer": "me@work.example",
        "location": "Zoom",
        "body_preview": "1:1 sync",
    })


def _write(p: Paths, lines, day="20260624"):
    path = p.spool_dir / f"events-{day}.ndjson"
    with path.open("a", encoding="utf-8") as fh:
        fh.write("".join(l + "\n" for l in lines))


def test_calendar_event_routes_to_enrichments(env):
    p, conn = env
    _write(p, [_cal_line()])
    assert SpoolTailer(p).process_available(conn) == 1
    assert events.count(conn) == 0  # NOT in the events table
    rows = conn.execute(
        "SELECT source, kind, title, attendees FROM enrichments").fetchall()
    assert len(rows) == 1
    assert rows[0]["source"] == "eventkit"
    assert rows[0]["kind"] == "calendar_event"
    assert rows[0]["title"] == "the user <> Alex"
    assert json.loads(rows[0]["attendees"]) == ["alex@x.com"]


def test_calendar_upsert_dedup(env):
    p, conn = env
    _write(p, [_cal_line(title="Old title")])
    assert SpoolTailer(p).process_available(conn) == 1
    _write(p, [_cal_line(title="New title")])  # same id, appended later
    assert SpoolTailer(p).process_available(conn) == 1
    rows = conn.execute("SELECT title FROM enrichments").fetchall()
    assert len(rows) == 1                       # upserted, not duplicated
    assert rows[0]["title"] == "New title"


def test_malformed_calendar_skipped(env):
    p, conn = env
    _write(p, [json.dumps({"id": "eventkit:x", "type": "calendar_event"})])  # no start
    assert SpoolTailer(p).process_available(conn) == 0
    assert conn.execute("SELECT COUNT(*) FROM enrichments").fetchone()[0] == 0


def test_enrichment_visible_to_read_path(env):
    p, conn = env
    _write(p, [_cal_line()])
    SpoolTailer(p).process_available(conn)
    rows = q.enrichments_in_window(
        conn, "2026-06-24T00:00:00Z", "2026-06-25T00:00:00Z")
    assert any(r["title"] == "the user <> Alex" and r["source"] == "eventkit"
               for r in rows)
