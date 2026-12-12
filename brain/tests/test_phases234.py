import json
from datetime import datetime, timedelta

from ambient.engine import triggers, weekly, workflows
from ambient.engine.daily_stats import _LOCAL
from ambient.ingest.normalize import normalize
from ambient.store import entities, events
from ambient.store.queries import iso_z, utc_now

_ID = [5000]


def _day_stat(store, date, payload):
    # Model a post-work-stretch row: get_day/get_range treat a payload without
    # deepwork_sessions as stale and recompute it from events, which a hand-built
    # fixture has none of. Default the key so fixtures represent rows that can
    # actually exist.
    payload.setdefault("deepwork_sessions", 1 if payload.get("deepwork_minutes") else 0)
    store.execute(
        "INSERT INTO daily_stats (date, computed_at, active_minutes, "
        "deepwork_minutes, focus_score, meetings, time_by_category, payload) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (date, iso_z(utc_now()), payload["active_minutes"],
         payload.get("deepwork_minutes", 0), payload.get("focus_score", 0), 0,
         json.dumps(payload.get("time_by_category", {})), json.dumps(payload)))


# --- Phase 2: honest mirror ---
def test_weekly_summary_aggregates(store):
    _day_stat(store, "2026-06-24", {"active_minutes": 300, "deepwork_minutes": 180,
              "meeting_minutes": 60, "longest_block_minutes": 120, "thrash_count": 2,
              "time_by_category": {"building": 200, "dealflow": 100}})
    _day_stat(store, "2026-06-25", {"active_minutes": 120, "deepwork_minutes": 60,
              "meeting_minutes": 30, "longest_block_minutes": 45, "thrash_count": 1,
              "time_by_category": {"comms": 120}})
    store.commit()
    s = weekly.weekly_summary(store, days=7)
    assert s["active_hours"] == 7.0              # (300+120)/60
    assert s["deepwork_hours"] == 4.0            # (180+60)/60
    assert s["avg_deepwork_minutes"] == 120      # (180+60)/2 working days
    assert s["longest_block_minutes"] == 120     # the week's best stretch, not a sum
    assert s["thrash_count"] == 3                # 2+1
    assert "avg_focus" not in s                  # retired: it inverted on long days
    assert s["time_by_category_pct"]["building"] == round(100 * 200 / 420)


def test_weekly_review_fires_monday(store):
    _day_stat(store, "2026-06-22", {"active_minutes": 100, "focus_score": 60,
              "time_by_category": {"building": 100}})
    store.commit()
    monday = datetime.now(_LOCAL).replace(hour=8)
    while monday.weekday() != 0:
        monday -= timedelta(days=1)
    cids = triggers.scan_weekly_review(store, monday)
    assert len(cids) == 1
    assert triggers.scan_weekly_review(store, monday) == []   # once/week


# --- Phase 4: watch & offer ---
# v2 dropped the standalone workflow_offer catch (low-signal); the underlying
# repeated-action detection engine remains and is still exercised here.
def test_repeated_actions_detects_and_excludes_personal(store):
    for _ in range(7):
        store.execute("INSERT INTO sessions (start_ts,end_ts,action,category,labeled) "
                      "VALUES (?,?,?,?,1)", (iso_z(utc_now()), iso_z(utc_now()),
                      "reviewing a pull request", "building"))
    for _ in range(8):
        store.execute("INSERT INTO sessions (start_ts,end_ts,action,category,labeled) "
                      "VALUES (?,?,?,?,1)", (iso_z(utc_now()), iso_z(utc_now()),
                      "watching youtube", "personal"))
    store.commit()
    reps = workflows.repeated_actions(store, min_count=6)
    actions = [a for a, _, _ in reps]
    assert "reviewing a pull request" in actions
    assert "watching youtube" not in actions      # personal excluded
