"""The session-start brief now surfaces the Ambient queue so the inbox is seen, not
remembered — the visibility half of the /ambient feeder."""

from datetime import timedelta

from ambient.engine import code
from ambient.store import decisions
from ambient.store.queries import iso_z, utc_now

NOW = utc_now()


def _new_catch(store, cid):
    store.execute("INSERT INTO catches (catch_id,trigger,status,dedup_key,payload) "
                  "VALUES (?,?,'new',?,'{}')", (cid, "briefing", f"d:{cid}"))


def test_queue_summary_empty_when_nothing_waiting(store):
    assert code._queue_summary(store) == ""          # no noise on an empty queue


def test_queue_summary_counts_catches_and_decisions(store):
    _new_catch(store, "c1")
    _new_catch(store, "c2")
    store.execute("INSERT INTO decisions(company,decision,source,created_at) "
                  "VALUES ('Acme','pass','manual',?)", (iso_z(NOW - timedelta(days=120)),))
    store.commit()
    s = code._queue_summary(store)
    assert "2 catches" in s and "1 decision" in s and "/ambient" in s


def test_brief_shows_queue_even_without_project_history(store):
    # a repo with no code sessions still gets the global Ambient-queue nudge
    _new_catch(store, "c1")
    store.commit()
    b = code.brief(store, "some-unknown-repo")
    assert b is not None and "Ambient queue" in b["markdown"]


def test_brief_none_when_truly_empty(store):
    assert code.brief(store, "some-unknown-repo") is None   # no project + no queue → nothing
