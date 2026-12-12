"""Style store: grounded candidates in, human accept/reject verdicts, ranked queue.

Enforces the load-bearing invariants: dedup on signature, the ONLY path to 'accepted'
is grade(accept), ranking is over the raw measured axes (no composite), and accept_rates
is a directly-counted rate from the gold set.
"""

import pytest

from ambient.store import styles


def _cand(sig, kind="style", source="detector", freq=5, appn=6, cons=0.83, eff=None, note="n"):
    return {
        "signature": sig, "kind": kind, "source": source,
        "frequency": freq, "applicable_n": appn, "consistency": cons, "effectiveness": eff,
        "evidence": {"metrics": {"frequency": freq, "applicable_n": appn, "consistency": cons},
                     "instances": [{"session_id": "abc123", "evidence": "ran test before edit"}],
                     "note": note},
        "provenance": ["abc123", "def456"],
        "principle": sig.split(":")[-1],
    }


def test_insert_and_dedup(store):
    sid = styles.insert(store, _cand("style:reproduce-before-fix"))
    assert sid
    # same signature → INSERT OR IGNORE → None (no duplicate)
    assert styles.insert(store, _cand("style:reproduce-before-fix")) is None
    rows = styles.list_by_status(store, "proposed")
    assert len(rows) == 1
    # evidence/provenance round-trip as parsed objects
    assert rows[0]["evidence"]["instances"][0]["session_id"] == "abc123"
    assert rows[0]["provenance"] == ["abc123", "def456"]


def test_ranking_is_over_raw_axes_no_composite(store):
    styles.insert(store, _cand("style:a", cons=0.5, freq=20))
    styles.insert(store, _cand("style:b", cons=0.9, freq=4))
    styles.insert(store, _cand("style:c", cons=0.9, freq=10))
    ranked = [r["signature"] for r in styles.list_by_status(store, "proposed")]
    # consistency desc, then frequency desc: c (0.9,10) > b (0.9,4) > a (0.5,20)
    assert ranked == ["style:c", "style:b", "style:a"]


def test_grade_is_the_only_path_to_accepted(store):
    sid = styles.insert(store, _cand("style:fan-out"))
    # proposed until graded
    assert styles.get(store, sid)["status"] == "proposed"
    assert styles.grade(store, sid, "accept", ranked_at=0.9) is True
    assert styles.get(store, sid)["status"] == "accepted"
    # the accepted principle shows up in accepted()
    assert any(r["style_id"] == sid for r in styles.accepted(store))
    # a gold-set row was written
    n = store.execute("SELECT COUNT(*) c FROM style_grades WHERE style_id=?", (sid,)).fetchone()["c"]
    assert n == 1


def test_reject_records_verdict_and_lands_nothing(store):
    sid = styles.insert(store, _cand("style:nope"))
    assert styles.grade(store, sid, "reject", note="situational, not a rule") is True
    assert styles.get(store, sid)["status"] == "rejected"
    assert styles.accepted(store) == []
    row = store.execute("SELECT verdict, note FROM style_grades WHERE style_id=?", (sid,)).fetchone()
    assert row["verdict"] == "reject" and row["note"] == "situational, not a rule"


def test_grade_rejects_bad_verdict(store):
    sid = styles.insert(store, _cand("style:x"))
    with pytest.raises(ValueError):
        styles.grade(store, sid, "maybe")


def test_grade_unknown_id_returns_false(store):
    assert styles.grade(store, "does-not-exist", "accept") is False


def test_accept_rates_is_a_counted_rate(store):
    a = styles.insert(store, _cand("style:a", source="detector"))
    b = styles.insert(store, _cand("style:b", source="detector"))
    c = styles.insert(store, _cand("proc:c", kind="procedure", source="usual_behavior"))
    styles.grade(store, a, "accept")
    styles.grade(store, b, "reject")
    styles.grade(store, c, "accept")
    rates = styles.accept_rates(store)
    assert rates["n"] == 3
    assert rates["rates"]["style:detector"] == {"accept_rate": 0.5, "n": 2}
    assert rates["rates"]["procedure:usual_behavior"] == {"accept_rate": 1.0, "n": 1}


def test_ensure_works_on_bare_connection(tmp_path, monkeypatch):
    # styles.ensure must make the module self-sufficient even without a full db.init.
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    sid = styles.insert(conn, _cand("style:bare"))
    assert sid
    assert styles.list_by_status(conn, "proposed")[0]["signature"] == "style:bare"
