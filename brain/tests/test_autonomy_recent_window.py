"""The recent-window earned-trust gate (the flywheel-turner).

trust_rung's acted_rate is measured over the most-recent N resolved catches, NOT all-time. Rationale: the all-time
rate is drowned by ancient pre-fix noise (256 historical catches), so no catch-precision fix could ever move the
earned-autonomy gate. A recent window reflects CURRENT catch quality, so fixes actually earn trust — while >=
MIN_RESOLVED WITHIN the window still prevents earning on thin recent data. Model-free.
"""

import ambient.engine.autonomy as aa
from ambient.engine import learn

_OLD = "2026-01-01T00:00:00Z"
_NEW = "2026-07-16T00:00:00Z"


def _catch(store, cid, created_at, status, trigger="t"):
    store.execute(
        "INSERT INTO catches(catch_id, created_at, trigger, payload, status, schema_v) VALUES (?,?,?,?,?,?)",
        (cid, created_at, trigger, "{}", status, 1))


def test_window_reads_recent_not_all_time(store):
    for i in range(40):
        _catch(store, f"o{i}", _OLD, "acted")        # old: a stellar all-time record (40/40 acted)
    for i in range(100):
        _catch(store, f"n{i}", _NEW, "ignored")      # recent: terrible (0/100 acted)
    store.commit()
    rec = learn.precision(store, recent_n=100)
    rec_rate = sum(p["acted"] for p in rec.values()) / sum(p["total"] for p in rec.values())
    assert rec_rate == 0.0                            # the window sees ONLY the recent (bad) catches
    assert aa.trust_rung(store) == 0                  # earns nothing despite the great ancient record


def test_window_earns_on_recent_good_even_if_all_time_is_below_the_gate(store):
    # 200 old ignored + 100 recent acted → ALL-TIME acted_rate = 100/300 = 0.33 (BELOW the 0.40 gate: the OLD code
    # would NOT earn), but recent-100 = 100/100 = 1.0 (the new window earns). This genuinely isolates the change:
    # it fails on all-time, passes on the window — that discrimination is the whole point.
    for i in range(200):
        _catch(store, f"o{i}", _OLD, "ignored")
    for i in range(100):
        _catch(store, f"n{i}", _NEW, "acted")
    store.commit()
    # sanity: all-time is genuinely below the gate, so this only earns BECAUSE of the recent window
    at = learn.precision(store)
    at_rate = sum(p["acted"] for p in at.values()) / sum(p["total"] for p in at.values())
    assert at_rate < aa.RUNG1_ACTED_RATE               # 0.33 < 0.40 — old all-time gate would earn nothing
    assert aa.trust_rung(store) >= 1                    # the window earns it — this is what turns the flywheel


def test_window_still_needs_min_resolved_within_it(store):
    for i in range(15):                               # only 15 recent resolved, all acted — below MIN_RESOLVED=20
        _catch(store, f"n{i}", _NEW, "acted")
    store.commit()
    assert aa.trust_rung(store) == 0                   # never earn on thin recent data, even at a perfect rate
