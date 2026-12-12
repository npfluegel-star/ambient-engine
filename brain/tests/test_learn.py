import json
from datetime import timedelta

from ambient.engine import learn
from ambient.store.queries import iso_z, utc_now


def _catch(store, cid, trigger, status, created=None):
    store.execute(
        "INSERT INTO catches (catch_id, trigger, status, payload, dedup_key, created_at) "
        "VALUES (?,?,?,?,?,?)",
        (cid, trigger, status, "{}", cid, created or iso_z(utc_now())))


def test_expire_catches(store):
    _catch(store, "old", "daily_briefing", "new", iso_z(utc_now() - timedelta(hours=8)))
    _catch(store, "fresh", "daily_briefing", "new", iso_z(utc_now()))
    assert learn.expire_catches(store) == 1
    statuses = dict(store.execute("SELECT catch_id, status FROM catches").fetchall())
    assert statuses["old"] == "ignored"
    assert statuses["fresh"] == "new"


def test_precision_and_tuning_tightens_noisy_trigger(store):
    # A noisy trigger: 6 catches, all ignored -> quality floors -> sensitivity drops.
    for i in range(6):
        _catch(store, f"d{i}", "relationship_drift", "ignored")
    # An earner: 6 acted -> quality 1.0 -> stays at the ceiling.
    for i in range(6):
        _catch(store, f"m{i}", "meeting_prep", "acted")

    prec = learn.precision(store)
    assert prec["relationship_drift"]["precision"] == 0.0
    assert prec["meeting_prep"]["precision"] == 1.0

    tuning = learn.update_tuning(store)
    assert tuning["relationship_drift"] < 1.0   # noisy -> less sensitive
    assert tuning["meeting_prep"] == 1.0        # earning -> stays at ceiling


def test_quality_separates_active_dismissal_from_passive_ignore(store):
    # Same acted-rate (2/8), but one trigger was actively 👎'd while the other was
    # merely auto-expired. The v2 quality model must punish the dismissal harder.
    for i in range(2):
        _catch(store, f"ia{i}", "t_ignored", "acted")
    for i in range(6):
        _catch(store, f"ig{i}", "t_ignored", "ignored")
    for i in range(2):
        _catch(store, f"da{i}", "t_dismissed", "acted")
    for i in range(6):
        _catch(store, f"dd{i}", "t_dismissed", "dismissed")

    prec = learn.precision(store)
    assert prec["t_ignored"]["precision"] == prec["t_dismissed"]["precision"] == 0.25

    qual = learn.quality(store)
    assert qual["t_ignored"]["quality"] > qual["t_dismissed"]["quality"]
    assert qual["t_dismissed"]["quality"] == 0.0   # actively rejected -> floored


def test_export_training_shape(store, tmp_path):
    store.execute(
        "INSERT INTO sessions (start_ts, end_ts, app_name, sample_text, action, "
        "weekday, hour, labeled) VALUES (?,?,?,?,?,?,?,1)",
        (iso_z(utc_now()), iso_z(utc_now()), "GitHub", "PR #42 diff",
         "reviewing a pull request", 2, 9))
    _catch(store, "c1", "meeting_prep", "acted")
    out = tmp_path / "train.jsonl"
    n = learn.export_training(store, str(out))
    assert n == 2
    recs = [json.loads(l) for l in out.read_text().splitlines()]
    kinds = {r["kind"] for r in recs}
    assert kinds == {"session", "catch"}
    sess = next(r for r in recs if r["kind"] == "session")
    assert sess["label"]["action"] == "reviewing a pull request"
