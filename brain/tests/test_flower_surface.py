"""The Flower F5-prereq — escalation surfacing. A bloom that needs the user emits ONE catch into the surface he drains;
a clean bloom stays silent; a run surfaces once (deduped), not on every tick."""

from ambient.engine import flower_surface
from ambient.store import catches


def _clean(store): return {"run_id": "r1", "needs_human": False, "summary": "1/1 done", "escalated": [], "dead": [],
                           "blocked": [], "budget": {"exhausted": False}}


def test_clean_bloom_surfaces_nothing(store):
    assert flower_surface.surface(store, _clean(store)) is None


def test_escalated_bloom_emits_one_catch(store):
    rep = {"run_id": "r2", "needs_human": True, "summary": "0/2 done",
           "escalated": [{"id": 1, "title": "irreversible thing"}], "dead": [], "blocked": [{"id": 2}],
           "budget": {"exhausted": False}}
    cid = flower_surface.surface(store, rep)
    assert cid == "flower-r2"
    row = store.execute("SELECT trigger, headline, rationale FROM catches WHERE catch_id=?", (cid,)).fetchone()
    assert row[0] == "flower_escalation" and "r2" in row[1] and "escalated" in row[2] and "blocked" in row[2]


def test_surfaces_once_per_run_deduped(store):
    rep = {"run_id": "r3", "needs_human": True, "summary": "halted",
           "escalated": [], "dead": [], "blocked": [], "budget": {"exhausted": True}}
    assert flower_surface.surface(store, rep) == "flower-r3"
    assert flower_surface.surface(store, rep) is None          # second call deduped — no spam
    n = store.execute("SELECT COUNT(*) FROM catches WHERE catch_id='flower-r3'").fetchone()[0]
    assert n == 1


def test_budget_exhaust_is_named_in_the_catch(store):
    rep = {"run_id": "r4", "needs_human": True, "summary": "halted", "escalated": [], "dead": [], "blocked": [],
           "budget": {"exhausted": True}}
    flower_surface.surface(store, rep)
    r = store.execute("SELECT rationale FROM catches WHERE catch_id='flower-r4'").fetchone()
    assert "BUDGET EXHAUSTED" in r[0]


def test_garbage_report_is_safe(store):
    assert flower_surface.surface(store, None) is None
    assert flower_surface.surface(store, {"needs_human": False}) is None
