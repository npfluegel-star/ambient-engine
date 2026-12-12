"""Phase 2 Component A — spread-mode mining (the load-bearing de-confounder).

The taste model is dormant because every source is label-homogeneous: normal mining only surfaces each source's
above-threshold "cream", so `detector` is all-accepts and cross-source is all-rejects → a (kind,source) genre baseline
out-ranks the model. Spread mode relaxes the per-source floors so the WITHIN-source gradient surfaces (low-consistency
detector techniques the user will likely REJECT — into the accept-bucket), with candidates keeping their REAL measured
axes (nothing invented). Model-free.
"""

from ambient.drive import mine
from ambient.drive.detectors import STYLE_TECHNIQUES


def _tally(overrides):
    t = {tech.name: {"good": 0, "applicable": 0, "good_sessions": [], "instances": []} for tech in STYLE_TECHNIQUES}
    t.update(overrides)
    return t


def test_spread_surfaces_low_consistency_detector_technique_with_honest_metrics():
    tech = STYLE_TECHNIQUES[0]
    # the user does this technique 4/10 applicable sessions → consistency 0.4: above SPREAD floor (0.3), below normal (0.6)
    tally = _tally({tech.name: {"good": 4, "applicable": 10, "good_sessions": ["s"] * 4, "instances": []}})

    normal = {c["signature"] for c in mine._detector_candidates(tally, spread=False)}
    spread = mine._detector_candidates(tally, spread=True)
    spread_sigs = {c["signature"] for c in spread}

    assert f"style:{tech.name}" not in normal          # 0.4 < 0.6 → the confound: never shown, so never a reject label
    assert f"style:{tech.name}" in spread_sigs         # 0.4 ≥ 0.3 → surfaced (a likely-reject in the detector bucket)
    cand = next(c for c in spread if c["signature"] == f"style:{tech.name}")
    assert cand["consistency"] == 0.4 and cand["source"] == "detector"   # REAL metric, not inflated to look strong


def test_spread_is_a_superset_never_drops_a_normal_candidate():
    tech = STYLE_TECHNIQUES[0]
    tally = _tally({tech.name: {"good": 9, "applicable": 10, "good_sessions": ["s"] * 9, "instances": []}})  # 0.9 strong
    normal = {c["signature"] for c in mine._detector_candidates(tally, spread=False)}
    spread = {c["signature"] for c in mine._detector_candidates(tally, spread=True)}
    assert normal and normal <= spread                 # relaxing floors only ever ADDS candidates


def test_below_the_spread_floor_still_excluded():
    """Spread widens what's shown but is still floored — pure-noise (consistency 0.1) does not surface."""
    tech = STYLE_TECHNIQUES[0]
    tally = _tally({tech.name: {"good": 1, "applicable": 10, "good_sessions": ["s"], "instances": []}})  # 0.1
    spread = {c["signature"] for c in mine._detector_candidates(tally, spread=True)}
    assert f"style:{tech.name}" not in spread
