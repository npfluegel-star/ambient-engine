"""The router scoreboard: a row per decision, the prompt NEVER stored, and honest reporting of the
not-yet-measured compliance case."""

import json

import pytest

from ambient.store import route_decisions as rd

_SHA = rd.sha("add a retry to the fetch hook")


def _row(**kw):
    d = {"session_id": "s1", "prompt_sha": _SHA, "route": "plain", "reason": "plain:default",
         "tokens_injected": 40, "dropped": []}
    d.update(kw)
    return d


def test_records_a_row_per_decision(store):
    ids = [rd.record(store, _row(route=r)) for r in ("none", "plain", "cub", "flower")]
    assert len(set(ids)) == 4
    assert store.execute("SELECT COUNT(*) FROM route_decisions").fetchone()[0] == 4


def test_prompt_text_is_never_stored(store):
    with pytest.raises(ValueError):
        rd.record(store, _row(prompt_sha="add a retry to the fetch hook"))
    assert store.execute("SELECT COUNT(*) FROM route_decisions").fetchone()[0] == 0


def test_sha_is_stable_and_opaque(store):
    assert rd.sha("x") == rd.sha("x") != rd.sha("y")
    assert len(rd.sha("x")) == 64


def test_unknown_route_rejected(store):
    with pytest.raises(ValueError):
        rd.record(store, _row(route="bloom"))


def test_dropped_is_stored_as_json(store):
    rid = rd.record(store, _row(dropped=["scouts", "judgment"]))
    got = store.execute("SELECT dropped FROM route_decisions WHERE id=?", (rid,)).fetchone()[0]
    assert json.loads(got) == ["scouts", "judgment"]


def test_complied_starts_null_and_backfills(store):
    rid = rd.record(store, _row())
    assert store.execute("SELECT complied FROM route_decisions WHERE id=?", (rid,)).fetchone()[0] is None
    assert rd.mark_complied(store, rid, True) is True
    assert store.execute("SELECT complied FROM route_decisions WHERE id=?", (rid,)).fetchone()[0] == 1
    assert rd.mark_complied(store, 99999, True) is False


def test_summary_says_not_yet_measured_rather_than_zero(store):
    rd.record(store, _row(route="plain", tokens_injected=30))
    rd.record(store, _row(route="cub", tokens_injected=70))
    s = rd.summary(store)
    assert s["total"] == 2 and s["graded"] == 0
    assert s["compliance_note"] == "not yet measured"
    assert all(r["compliance"] is None for r in s["routes"])
    assert s["mean_tokens"] == 50.0


def test_summary_reports_compliance_where_known(store):
    a = rd.record(store, _row(route="cub", tokens_injected=60))
    rd.record(store, _row(route="cub", tokens_injected=60))
    rd.mark_complied(store, a, True)
    s = rd.summary(store)
    cub = [r for r in s["routes"] if r["route"] == "cub"][0]
    assert cub["n"] == 2 and cub["graded"] == 1 and cub["compliance"] == 1.0
    assert "1 of 2" in s["compliance_note"]


def test_summary_counts_capped_decisions(store):
    rd.record(store, _row(dropped=[]))
    rd.record(store, _row(dropped=["scouts"]))
    assert rd.summary(store)["decisions_with_drops"] == 1


def test_recent_is_newest_first(store):
    a = rd.record(store, _row(route="plain"))
    b = rd.record(store, _row(route="cub"))
    assert [r["id"] for r in rd.recent(store, limit=2)] == [b, a]


def test_ensure_is_idempotent(store):
    rd.ensure(store)
    rd.ensure(store)
    rd.record(store, _row())
    assert rd.summary(store)["total"] == 1


# --- per-block visibility (added after the 2026-07-29 live audit) --------------------------------

def test_blocks_are_recorded_and_counted(store):
    rd.ensure(store)
    rd.record(store, {"session_id": "a", "prompt_sha": rd.sha("p1"), "route": "cub",
                      "tokens_injected": 180, "blocks": ["cub", "sharpen"]})
    rd.record(store, {"session_id": "b", "prompt_sha": rd.sha("p2"), "route": "plain",
                      "tokens_injected": 90, "blocks": ["dead_ends"]})
    s = rd.summary(store)
    assert s["blocks"] == {"cub": 1, "sharpen": 1, "dead_ends": 1}
    assert s["rows_with_blocks"] == 2


def test_sharpen_is_answerable_from_the_scoreboard(store):
    """The whole point: 'has the sharpen block ever fired?' must be answerable from data. Before the
    blocks column, a plain row at 165 tokens could have been dead-ends, scouts or sharpen."""
    rd.ensure(store)
    rd.record(store, {"session_id": "a", "prompt_sha": rd.sha("x"), "route": "plain",
                      "tokens_injected": 165, "blocks": ["dead_ends"]})
    assert rd.summary(store)["blocks"].get("sharpen") is None
    rd.record(store, {"session_id": "b", "prompt_sha": rd.sha("y"), "route": "plain",
                      "tokens_injected": 165, "blocks": ["sharpen"]})
    assert rd.summary(store)["blocks"].get("sharpen") == 1


def test_blocks_column_migrates_onto_an_existing_table(store):
    """Rows predate the column — ensure() must ALTER, not recreate, and old rows must survive."""
    rd.ensure(store)
    store.execute("ALTER TABLE route_decisions RENAME TO _old")
    store.executescript(rd._ENSURE)          # the pre-migration schema
    store.execute("INSERT INTO route_decisions (prompt_sha, route, tokens_injected) VALUES (?,?,?)",
                  (rd.sha("legacy"), "plain", 42))
    store.commit()
    rd.ensure(store)                          # must add `blocks` without dropping the row
    cols = {r[1] for r in store.execute("PRAGMA table_info(route_decisions)")}
    assert "blocks" in cols
    assert store.execute("SELECT COUNT(*) FROM route_decisions").fetchone()[0] == 1
    assert rd.summary(store)["rows_with_blocks"] == 0     # legacy row has no blocks, and that's honest
