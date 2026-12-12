import json
from datetime import timedelta

from ambient.engine import learn, triggers
from ambient.ingest.normalize import normalize
from ambient.store import catches, entities, events
from ambient.store.queries import iso_z, utc_now

_ID = [0]


def _seed(store, name, n, days_ago, app="Google Chrome"):
    eid = entities.get_or_create(store, name)
    base = utc_now() - timedelta(days=days_ago)
    for i in range(n):
        _ID[0] += 1
        events.insert_event(store, normalize({
            "id": f"0190a1b2-c3d4-7e5f-8a9b-{_ID[0]:012d}",
            "ts": iso_z(base - timedelta(minutes=i)), "type": "focus_switch",
            "app": "com.x", "app_name": app, "window_title": name}))
    store.execute("UPDATE events SET entity_id = ? WHERE window_title = ? "
                  "AND entity_id IS NULL", (eid, name))
    return eid


def _meeting(store, uid, title, end_days_ago):
    end = utc_now() - timedelta(days=end_days_ago)
    store.execute('INSERT INTO enrichments (id, source, kind, title, start, "end") '
                  "VALUES (?,?,?,?,?,?)",
                  (f"eventkit:{uid}", "eventkit", "calendar_event", title,
                   iso_z(end - timedelta(minutes=30)), iso_z(end)))


def test_relationship_drift_fires_and_dedups(store):
    # A work entity (calendar-corroborated -> 'deal') deeply engaged then gone quiet:
    # 40 touches, last ~16d ago -> past the raised 14-day cold bar.
    _seed(store, "Acme Deal", 40, days_ago=16)
    _meeting(store, "m0", "Acme Deal kickoff", end_days_ago=30)
    store.commit()
    cids = triggers.scan_relationship_drift(store, utc_now())
    assert len(cids) == 1
    assert store.execute(
        "SELECT trigger FROM catches").fetchone()["trigger"] == "relationship_drift"
    assert triggers.scan_relationship_drift(store, utc_now()) == []  # dedup per day


def test_follow_up_fires(store):
    _seed(store, "Alex Deal", 5, days_ago=2)
    _meeting(store, "m1", "Sync with Alex Deal", end_days_ago=2)   # met, no follow-through
    store.commit()
    cids = triggers.scan_follow_up(store, utc_now())
    assert len(cids) == 1
    assert store.execute("SELECT trigger FROM catches").fetchone()["trigger"] == "follow_up"


def test_generic_entity_excluded_from_drift(store):
    _seed(store, "Google", 40, days_ago=16)        # generic app name — kind-gated out
    store.commit()
    assert triggers.scan_relationship_drift(store, utc_now()) == []


def test_export_training_excludes_personal(store, tmp_path):
    for app, action, cat in (("Terminal", "reviewing a PR", "building"),
                             ("Chrome", "watching youtube", "personal")):
        store.execute(
            "INSERT INTO sessions (start_ts, end_ts, app_name, action, category, "
            "labeled) VALUES (?,?,?,?,?,1)",
            (iso_z(utc_now()), iso_z(utc_now()), app, action, cat))
    store.commit()
    out = tmp_path / "corpus.jsonl"
    learn.export_training(store, str(out))
    actions = [json.loads(l)["label"].get("action")
               for l in out.read_text().splitlines() if l and '"session"' in l]
    assert "reviewing a PR" in actions
    assert "watching youtube" not in actions       # personal stays out of the work model


def test_grade_catch_updates_status(store):
    from ambient.mcp import server
    catches.insert(store, {"catch_id": "g1", "trigger": "briefing", "headline": "x",
                           "window": {"from": iso_z(utc_now()), "to": iso_z(utc_now())},
                           "summary": "x"}, None, "briefing:g1")
    store.commit()
    assert server.grade_catch("g1", "bad")["graded"] == "dismissed"
    assert server.grade_catch("g1", "good")["graded"] == "acted"


def test_grade_catch_with_note(store):
    from ambient.mcp import server
    catches.insert(store, {"catch_id": "n1", "trigger": "briefing", "headline": "x",
                           "window": {"from": iso_z(utc_now()), "to": iso_z(utc_now())},
                           "summary": "x"}, None, "briefing:n1")
    store.commit()
    out = server.grade_catch("n1", "down", "wrong timing, stale")
    assert out["graded"] == "dismissed" and out["note"] == "wrong timing, stale"
    row = store.execute("SELECT status, feedback FROM catches WHERE catch_id='n1'").fetchone()
    assert row["status"] == "dismissed"
    assert row["feedback"] == "wrong timing, stale"
