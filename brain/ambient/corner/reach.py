"""The Corner — reach-engine.

The "make me reach" state machine. Given a technique's current state and this session's
outcome, decide what to deliver and how the state advances:

    unseen   --miss-->  REVEAL   -> exposed      (teach it once)
    exposed  --miss-->  REACH    -> reaching     (withhold; make him reach)
    reaching --miss-->  REACH    -> reaching     (keep reaching)
    any      --good-->  (silent) -> good_streak++; at K -> internalized  (fade)
    internalized --miss--> REACH -> reaching     (regression: re-open, gently)

Delivery kinds: "reveal" | "reach" | None (stay quiet).
"""

from __future__ import annotations

from dataclasses import dataclass

INTERNALIZE_K = 5  # consecutive clean "good" opportunities before a coached technique fades


@dataclass
class Decision:
    delivery: str | None      # "reveal" | "reach" | None
    state: str
    exposures: int
    reaches: int
    good_streak: int


def advance(cur: dict, outcome: str) -> Decision:
    state = cur["state"]
    exposures = cur["exposures"]
    reaches = cur["reaches"]
    streak = cur["good_streak"]

    if outcome == "good":
        streak += 1
        # Only fade a technique we ACTUALLY coached. A technique the user already does right
        # stays 'unseen' and armed — it must never go quiet before it has ever taught him,
        # or it silences itself on competent sessions and never shows up (the "too quiet"
        # failure). Consistent good only internalizes from exposed/reaching.
        if state in ("exposed", "reaching") and streak >= INTERNALIZE_K:
            state = "internalized"
        return Decision(None, state, exposures, reaches, streak)

    if outcome == "miss":
        streak = 0  # broke the good run
        if state == "unseen":
            return Decision("reveal", "exposed", exposures + 1, reaches, streak)
        # exposed, reaching, or a regression from internalized all get the reach
        return Decision("reach", "reaching", exposures, reaches + 1, streak)

    # "na" — technique didn't apply; no change, no delivery
    return Decision(None, state, exposures, reaches, streak)
