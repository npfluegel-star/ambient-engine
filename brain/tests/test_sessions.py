from datetime import timedelta

from ambient.engine import behavior, sessions
from ambient.ingest.normalize import normalize
from ambient.store import entities, events
from ambient.store.queries import iso_z, utc_now


def _ev(i, app, title, ts):
    return normalize({
        "id": f"0190a1b2-c3d4-7e5f-8a9b-0000000007{i:02d}",
        "ts": ts, "type": "focus_switch", "app": app, "app_name": app.split(".")[-1],
        "window_title": title, "dwell_seconds": 60,
    })


def test_build_sessions_groups_by_app_and_gap(store):
    now = utc_now()
    # App A: 3 contiguous events (1-min gaps), ~20 min ago.
    for k, m in enumerate((20, 19, 18)):
        events.insert_event(store, _ev(k, "com.github", "PR #42", iso_z(now - timedelta(minutes=m))))
    # App B: one event 10 min ago (8-min gap from A => new session).
    events.insert_event(store, _ev(7, "com.mail", "draft to Acme", iso_z(now - timedelta(minutes=10))))
    # A very recent event (< gap) must NOT be sessionized yet.
    events.insert_event(store, _ev(8, "com.mail", "live", iso_z(now)))

    n = sessions.build_sessions(store)
    assert n == 2
    rows = store.execute("SELECT app_name, event_count FROM sessions ORDER BY start_ts").fetchall()
    assert [r["app_name"] for r in rows] == ["github", "mail"]
    assert rows[0]["event_count"] == 3
    # The live event stays unsessioned.
    assert store.execute("SELECT COUNT(*) FROM events WHERE session_id IS NULL").fetchone()[0] == 1


def test_label_sessions_noop_without_ollama(store):
    now = utc_now()
    events.insert_event(store, _ev(0, "com.x", "thing", iso_z(now - timedelta(minutes=10))))
    sessions.build_sessions(store)
    assert sessions.label_sessions(store, use_llm=False) == 0


def test_usual_behavior_aggregates(store):
    eid = entities.get_or_create(store, "Acme Corp")
    # Two sessions of the same action in GitHub on weekday 2 (Wed), hour 9.
    for _ in range(2):
        store.execute(
            "INSERT INTO sessions (start_ts, end_ts, app_name, entity_id, "
            "event_count, dwell_seconds, action, weekday, hour, labeled) "
            "VALUES (?,?,?,?,?,?,?,?,?,1)",
            (iso_z(utc_now()), iso_z(utc_now()), "GitHub", eid, 5, 300,
             "reviewing pull requests", 2, 9))
    out = behavior.usual_behavior(store, app="git")
    assert out["patterns"], "expected at least one pattern"
    p = out["patterns"][0]
    assert p["app"] == "GitHub"
    assert p["action"] == "reviewing pull requests"
    assert p["times_seen"] == 2
    assert "Wed" in p["weekdays"]
    assert "Acme Corp" in p["entities"]
