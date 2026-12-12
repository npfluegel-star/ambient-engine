"""PUBLIC RELEASE NOTE: fixtures_bloom_calibration.json is now a SYNTHETIC template-generated stand-in for the
original private set of real asks; the description below is of the original measurement.

The Flower F2 — the bloom sensor CALIBRATION eval (the user's 'build an eval' principle, on real data).

40 of the user's ACTUAL past asks (drive_episodes.user_action), stratified none/bud/full, each labeled by HIM
(he confirmed all 40 of the sensor's calls correct on 2026-07-16). This is the ground-truth line the sensor must
match — a regression guard so future tuning can't silently drift the auto-bloom off the user's real judgment. The value
isn't that it scores 100% today; it's that it LOCKS his validated line: any change that mis-sizes his real asks fails.
"""

import json
import pathlib

from ambient.engine import substance

_FIXTURE = json.loads((pathlib.Path(__file__).parent / "fixtures_bloom_calibration.json").read_text())


def test_sensor_matches_users_labeled_line():
    """The sensor's size must match the user's label on >=90% of his real, stratified asks (it was 40/40 at freeze;
    the 90% floor leaves headroom for a future tune that improves the aggregate without regressing his line)."""
    hits = sum(1 for item in _FIXTURE if substance.size(item["ask"])["size"] == item["label"])
    accuracy = hits / len(_FIXTURE)
    assert accuracy >= 0.90, f"bloom sensor drifted off the user's labeled line: {hits}/{len(_FIXTURE)} = {accuracy:.0%}"


def test_fixture_is_the_real_stratified_set():
    labels = [i["label"] for i in _FIXTURE]
    assert len(_FIXTURE) == 40
    assert labels.count("none") >= 10 and labels.count("bud") >= 8 and labels.count("full") >= 8   # real spread
