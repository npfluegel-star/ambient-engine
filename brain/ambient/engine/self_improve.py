"""The self-improve CAGE (The Flower, F4 — the harness, not the learner).

The user chose AUTONOMOUS self-improvement (the flower evolves its own orchestration on measured wins, no ratification).
That is only safe because of ONE invariant: the autonomous path can NEVER touch the judge (the Standard / oracle /
gate / critic). This module is the sole entry point for autonomous self-modification, and it makes that invariant
structural:

  1. It routes EVERY proposal through `selfrewrite.propose` — frozen-judge default-deny + full-stack promote gate +
     reversibility governance (all F0-hardened).
  2. It has NO authority token, so it CANNOT `designate` anything rewritable — it can only ever propose changes to
     capabilities a HUMAN already opened, and the judge is frozen by default-deny + the belt-and-suspenders regex.
  3. An explicit `is_frozen` pre-check (redundant with #1) makes the guarantee testable at THIS layer.

NO LEARNING LOGIC yet. What to change / when to change it (evolving stances, bloom-sizing, rubrics on measured wins)
is DEFERRED until the flower has a real corpus of runs to learn from — building the learner over one bloom would be
theater. This is the cage; the animal comes later. Model-free.
"""

from __future__ import annotations

import sqlite3
from typing import Any

SELF_IMPROVE_AUTHOR = "flower_self_improve"     # a stable, un-privileged author — never a human, never a judge


def propose_change(conn: sqlite3.Connection, target_capability: str, new_content: str, rationale: str,
                   oracle_content_now: str, *, transcript_path: str | None = None,
                   claimed: dict | None = None) -> dict[str, Any]:
    """The autonomous self-improve petal's ONLY way to modify the flower's own machinery. Fails CLOSED on the judge:
    a judge-like target is rejected here (explicit) AND by selfrewrite (default-deny) — it can never reach 'admitted'.
    Returns selfrewrite's verdict (frozen | rejected | admitted) tagged self_improve=True."""
    from ambient.engine import selfrewrite

    # Explicit, testable frozen pre-check — the guarantee stated at this layer, not just inherited. (selfrewrite
    # re-checks it too; both must agree the judge is untouchable.)
    if selfrewrite.is_frozen(conn, target_capability):
        return {"verdict": "frozen", "self_improve": True,
                "reasons": [f"'{target_capability}' is (part of) the judging apparatus — the autonomous self-improve "
                            "petal may NEVER rewrite the judge (Schaul's theorem: a loop can't self-correct its own "
                            "feedback). Only a human changes the judge."]}

    # Non-judge target: route through the full stack. The petal has no authority token, so if the capability wasn't
    # human-designated rewritable, selfrewrite's default-deny returns 'frozen' anyway — it can only land changes to
    # what the user already opened, and only if the unfakeable oracle admits + rollback is governed.
    out = selfrewrite.propose(conn, target_capability, new_content, rationale, SELF_IMPROVE_AUTHOR,
                              oracle_content_now, transcript_path, claimed)
    out["self_improve"] = True
    return out
