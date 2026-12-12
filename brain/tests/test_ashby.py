"""Pillar 3 — Ashby requisite-variety monitor: the verifier must keep pace with generator variety, else
ratchet (add checks) or attenuate (narrow the generator)."""

from ambient.engine import ashby


def test_verifier_keeps_pace():
    r = ashby.requisite_variety(generator_variety=3, verifier_variety=4)
    assert r["keeps_pace"] is True and r["levers"] == [] and r["deficit"] == 0.0


def test_verifier_falls_behind_offers_both_levers():
    r = ashby.requisite_variety(generator_variety=10, verifier_variety=3)
    assert r["keeps_pace"] is False and r["deficit"] == 7.0
    assert any("RATCHET" in l for l in r["levers"]) and any("ATTENUATE" in l for l in r["levers"])


def test_margin_demands_headroom():
    # require the verifier to have 1.5x the generator's variety
    r = ashby.requisite_variety(generator_variety=4, verifier_variety=5, margin=1.5)
    assert r["keeps_pace"] is False and r["deficit"] == 1.0        # need 6, have 5


def test_edge_zero_generator():
    assert ashby.requisite_variety(0, 0)["keeps_pace"] is True
