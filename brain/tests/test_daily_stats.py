from datetime import timedelta

from ambient.engine import daily_stats
from ambient.engine.daily_stats import today_local
from ambient.ingest.normalize import normalize
from ambient.store import events
from ambient.store.queries import iso_z, utc_now


def _ev(store, i, ts, app_name="Terminal", app="com.apple.Terminal"):
    events.insert_event(store, normalize({
        "id": f"0190a1b2-c3d4-7e5f-8a9b-{i:012d}",
        "ts": ts, "type": "screen_ocr", "app": app,
        "app_name": app_name, "window_title": "work"}))


def _categorize_all(store, category):
    """Attach every event to one session carrying `category` — engaged_intervals
    reads the category off the joined session, not off the app name."""
    store.commit()
    row = store.execute("SELECT MIN(ts) a, MAX(ts) b, COUNT(*) n FROM events").fetchone()
    cur = store.execute(
        "INSERT INTO sessions (start_ts, end_ts, app_name, event_count, category, "
        "labeled) VALUES (?,?,?,?,?,1)",
        (row["a"], row["b"], "Google Chrome", row["n"], category))
    store.execute("UPDATE events SET session_id = ?", (cur.lastrowid,))
    store.commit()


def test_engaged_time_bridges_short_gaps(store):
    now = utc_now()
    base = now - timedelta(minutes=40)
    # 31 Terminal events at 1-min spacing => 30 min of 60s (engaged) gaps.
    for i in range(31):
        _ev(store, i, iso_z(base + timedelta(minutes=i)))
    store.commit()

    out = daily_stats.compute_for_day(store, today_local())
    assert 29 <= out["active_minutes"] <= 31                 # ~30 min engaged
    assert 29 <= out["time_by_category"]["building"] <= 31   # Terminal -> building
    assert out["deepwork_minutes"] >= 25                     # one long building block
    assert out["focus_score"] >= 80


def test_engaged_time_excludes_real_breaks(store):
    now = utc_now()
    base = now - timedelta(minutes=60)
    _ev(store, 0, iso_z(base))
    _ev(store, 1, iso_z(base + timedelta(minutes=2)))    # 2-min gap: engaged
    _ev(store, 2, iso_z(base + timedelta(minutes=20)))   # 18-min gap: break, dropped
    _ev(store, 3, iso_z(base + timedelta(minutes=22)))   # 2-min gap: engaged
    store.commit()

    out = daily_stats.compute_for_day(store, today_local())
    assert 3 <= out["active_minutes"] <= 5               # ~4 min, the 18-min break excluded


def test_get_day_persists_and_reads_back(store):
    daily_stats.compute_for_day(store, today_local())
    assert store.execute("SELECT date FROM daily_stats").fetchone()["date"] == today_local()
    assert daily_stats.get_day(store)["date"] == today_local()


# --- work stretches: the fix for a score that fell as real output rose. ---

def test_work_to_work_switching_is_one_stretch():
    """building -> dealflow -> research is work staying work. Per-category blocks
    shredded this into three sub-15-min blocks worth zero deep work; it is one
    45-minute stretch."""
    runs = [["building", 15.0], ["dealflow", 15.0], ["research", 15.0]]
    out = daily_stats._work_stretches(runs)
    assert [s["label"] for s in out] == ["work"]
    assert out[0]["minutes"] == 45.0


def test_personal_breaks_a_work_stretch():
    runs = [["building", 30.0], ["personal", 20.0], ["building", 30.0]]
    out = daily_stats._work_stretches(runs)
    assert [s["label"] for s in out] == ["work", "personal", "work"]
    assert [s["minutes"] for s in out] == [30.0, 20.0, 30.0]


def test_meetings_bound_a_stretch_without_being_work():
    runs = [["building", 30.0], ["meetings", 30.0], ["dealflow", 30.0]]
    out = daily_stats._work_stretches(runs)
    assert [s["label"] for s in out] == ["work", "meetings", "work"]


def test_blip_is_absorbed_not_a_break():
    """A sub-BLIP_MIN glance at personal must not split a long work stretch."""
    runs = [["building", 40.0], ["personal", 0.5], ["building", 40.0]]
    out = daily_stats._work_stretches(runs)
    assert [s["label"] for s in out] == ["work"]
    assert out[0]["minutes"] == 80.5


def test_stretch_is_attributed_to_its_dominant_category():
    runs = [["building", 50.0], ["dealflow", 10.0]]
    out = daily_stats._work_stretches(runs)
    assert out[0]["top_category"] == "building"


def test_work_stretch_never_reports_a_non_work_top_category():
    """Absorbed blips can put more personal than work minutes inside a 'work'
    stretch; longest_block_category must still name work, not contradict itself."""
    runs = [["building", 2.0]] + [x for _ in range(6)
                                  for x in ([["personal", 1.9], ["building", 1.0]])]
    out = daily_stats._work_stretches(runs)
    assert out[0]["label"] == "work"
    assert out[0]["by_cat"]["personal"] > out[0]["by_cat"]["building"]  # the setup
    assert out[0]["top_category"] == "building"


def _thrash(runs):
    stretches = daily_stats._work_stretches(runs)
    from itertools import groupby
    chain = [k for k, _ in groupby(s["label"] for s in stretches
                                   if s["label"] != "meetings")]
    return sum(1 for a, b, c in zip(chain, chain[1:], chain[2:])
               if a == "work" and b == "personal" and c == "work")


def test_thrash_counts_a_real_round_trip():
    assert _thrash([["building", 40.0], ["personal", 20.0], ["dealflow", 40.0]]) == 1


def test_thrash_counts_a_break_that_a_meeting_interrupts():
    """A meeting is transparent, so it must MERGE the personal time either side of
    it — not split one break into two adjacent tokens that match nothing."""
    runs = [["building", 41.0], ["personal", 20.0], ["meetings", 29.0],
            ["personal", 21.0], ["dealflow", 59.0]]
    assert _thrash(runs) == 1


def test_meeting_between_work_is_not_thrash():
    assert _thrash([["building", 40.0], ["meetings", 30.0], ["dealflow", 40.0]]) == 0


def test_thrash_counts_each_round_trip():
    runs = [["building", 30.0], ["personal", 10.0], ["dealflow", 30.0],
            ["personal", 10.0], ["research", 30.0]]
    assert _thrash(runs) == 2


def test_varied_work_day_reports_deepwork_and_no_thrash(store):
    """The regression this fix exists for: a long day of work→work switching used to
    report ~0 deep work. It must now report the real stretch and zero thrash."""
    now = utc_now()
    base = now - timedelta(minutes=90)
    apps = [("Terminal", "com.apple.Terminal"),          # building
            ("Notion", "com.notion.id"),                 # research
            ("Microsoft Outlook", "com.microsoft.Outlook")]  # comms
    for i in range(61):
        app_name, app = apps[(i // 5) % len(apps)]       # switch category every 5 min
        _ev(store, i, iso_z(base + timedelta(minutes=i)), app_name=app_name, app=app)
    store.commit()

    out = daily_stats.compute_for_day(store, today_local())
    assert out["deepwork_minutes"] >= 55        # one ~60-min stretch, not 12 blips
    assert out["deepwork_sessions"] == 1
    assert out["longest_block_minutes"] >= 55
    assert out["thrash_count"] == 0             # never left work


def test_get_day_recomputes_a_stale_row_rather_than_returning_nulls(store):
    """A daemon still holding the pre-change module keeps writing old-shape rows.
    get_day must not hand those to callers: precompute does .get() on the newer
    facts and would narrate the literal string "None" to the user as measured fact."""
    import json as _json
    now = utc_now()
    base = now - timedelta(minutes=40)
    for i in range(31):
        _ev(store, i, iso_z(base + timedelta(minutes=i)))
    store.commit()
    today = today_local()
    store.execute(
        "INSERT INTO daily_stats (date, computed_at, active_minutes, "
        "deepwork_minutes, focus_score, meetings, time_by_category, payload) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (today, iso_z(now), 30, 194, 35, 0, "{}",
         _json.dumps({"date": today, "active_minutes": 30, "deepwork_minutes": 194,
                      "focus_score": 35})))          # old shape: no newer facts
    store.commit()

    out = daily_stats.get_day(store, today)
    assert out["deepwork_sessions"] is not None
    assert out["longest_block_minutes"] is not None
    assert out["thrash_count"] is not None


def test_get_range_also_heals_stale_rows(store):
    """get_range is what weekly_summary, the cloud feed and my_stats read through.
    It bypassed the staleness check at first, which is exactly how two deep-work
    meanings got averaged into one trend."""
    import json as _json
    now = utc_now()
    base = now - timedelta(minutes=40)
    for i in range(31):
        _ev(store, i, iso_z(base + timedelta(minutes=i)))
    store.commit()
    today = today_local()
    store.execute(
        "INSERT INTO daily_stats (date, computed_at, active_minutes, "
        "deepwork_minutes, focus_score, meetings, time_by_category, payload) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (today, iso_z(now), 30, 194, 35, 0, "{}",
         _json.dumps({"date": today, "active_minutes": 30, "deepwork_minutes": 194,
                      "focus_score": 35})))          # old shape
    store.commit()

    days = daily_stats.get_range(store, days=7)
    assert days and all("deepwork_sessions" in d for d in days)


def test_recompute_stale_refreshes_only_old_semantics_rows(store):
    """Rows written before the work-stretch change hold smaller, differently-meant
    deepwork_minutes. Mixing them into one trend is the bug this clears."""
    import json as _json
    now = utc_now()
    base = now - timedelta(minutes=40)
    for i in range(31):
        _ev(store, i, iso_z(base + timedelta(minutes=i)))
    store.commit()
    today = today_local()

    # A stale row: old payload shape (no deepwork_sessions), understated deep work.
    store.execute(
        "INSERT INTO daily_stats (date, computed_at, active_minutes, "
        "deepwork_minutes, focus_score, meetings, time_by_category, payload) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (today, iso_z(now), 30, 0, 12, 0, "{}",
         _json.dumps({"date": today, "active_minutes": 30, "deepwork_minutes": 0,
                      "focus_score": 12})))
    store.commit()

    assert daily_stats.recompute_stale(store) == 1
    fresh = daily_stats.get_day(store, today)
    assert "deepwork_sessions" in fresh          # re-measured on the new semantics
    assert fresh["deepwork_minutes"] >= 25       # the real block, not the stale 0

    # Already-fresh rows are left alone.
    assert daily_stats.recompute_stale(store) == 0


def test_personal_time_is_not_deep_work(store):
    """A long YouTube block used to score as deep work — it isn't."""
    now = utc_now()
    base = now - timedelta(minutes=50)
    for i in range(41):
        _ev(store, i, iso_z(base + timedelta(minutes=i)),
            app_name="Google Chrome", app="com.google.Chrome")
    _categorize_all(store, "personal")

    out = daily_stats.compute_for_day(store, today_local())
    assert out["time_by_category"].get("personal", 0) >= 35
    assert out["deepwork_minutes"] == 0
    assert out["deepwork_sessions"] == 0
    assert out["longest_block_minutes"] == 0
