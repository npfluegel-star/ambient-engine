"""Violation detector (LAW 6) — find principles the user keeps having to enforce by hand.

A "rule that keeps getting violated is a hook waiting to be born": a re-violation = an episode where the user
had to INTERVENE (`action_class` in redline/rebuild/pivot/correct — the model did something he rejected).
Group these by a canonical principle; one that recurs above threshold and is MECHANIZABLE (a deterministic
hook could enforce it) is a candidate to promote from a soft nudge to a harness-enforced HOOK. The rest are
surfaced too, as "recurring — needs a human rule, not a hook".

IMPORTANT — we do NOT gate on the redline `flagged` field. `flagged=1 AND intervention` is exactly the
redline gate's TRUE-POSITIVE predicate (engine/redline.gate_eval) — the soft gate correctly PREDICTING a
redline. Filtering on it would INVERT the priority: a principle where the soft nudge works best would look
like it's failing most. What justifies a HOOK is recurrence of the violation itself (the user keeps stepping
in), independent of whether the advisory gate fired. (Gate hit-vs-miss per case is a future score
refinement, not the filter.)

Model-free (grouping is keyword + normalized-text). Mirrors engine/friction.py. Empty-safe.
"""

from __future__ import annotations

import re
import sqlite3

from ambient.store import episodes, violations

_MIN_COUNT = 3
_INTERVENTION = {"redline", "rebuild", "pivot", "correct"}

# The ONLY principles a deterministic hook can enforce today. Keyed by feedback-* slug → (match keywords,
# the hook a supervised /plan build would produce). Everything else is recurring-but-not-mechanizable.
_MECHANIZABLE: dict[str, dict] = {
    "feedback-verify-before-commit": {
        "keywords": ("verify before commit", "run the test", "test before", "didn't run the test",
                     "commit without", "untested", "run the suite before", "ran the tests"),
        "hook_kind": "PreToolUse on `git commit` — block the commit if no test run is detected this session",
    },
    "feedback-incremental-commits": {
        "keywords": ("mega-commit", "one big commit", "smaller commit", "incremental commit",
                     "break it into", "several small commit", "one giant commit"),
        "hook_kind": "PreToolUse on `git commit` — warn when the staged diff exceeds a size threshold",
    },
}


def _canonical(principle: str | None, user_action: str | None) -> tuple[str, bool, str | None]:
    """Map a flagged intervention to (principle_id, mechanizable, hook_kind). A mechanizable match keys on
    its feedback-* slug; everything else keys on the normalized principle text (surfaced, not promotable)."""
    text = f"{principle or ''} {user_action or ''}".lower()
    for pid, spec in _MECHANIZABLE.items():
        if any(k in text for k in spec["keywords"]):
            return pid, True, spec["hook_kind"]
    norm = re.sub(r"[^a-z0-9 ]", "", (principle or "").lower()).strip()[:60]
    return (norm or "unspecified"), False, None


def scan(conn: sqlite3.Connection, min_count: int = _MIN_COUNT, top: int = 20) -> list[dict]:
    """Detect recurring gate-failed violations, upsert candidates, return them ranked by score.
    score = count × (2 if mechanizable else 1) so promotable principles lead the queue. Empty-safe."""
    groups: dict[str, dict] = {}
    for ep in episodes.all_episodes(conn):
        if ep.get("action_class") not in _INTERVENTION:
            continue   # only the user's interventions = the rule being violated (NOT gated on the soft `flagged`)
        if not (ep.get("principle") or "").strip():
            continue   # no inferred principle → can't attribute a recurring rule; skip (avoid an "unspecified" bucket)
        pid, mech, hook = _canonical(ep.get("principle"), ep.get("user_action"))
        g = groups.setdefault(pid, {"count": 0, "text": ep.get("principle") or pid,
                                    "example": ep.get("user_action"), "mechanizable": mech, "hook_kind": hook})
        g["count"] += 1

    cands: list[dict] = []
    for pid, g in groups.items():
        if g["count"] < min_count:
            continue
        cands.append({"principle_id": pid, "principle_text": g["text"], "count": g["count"],
                      "score": float(g["count"] * (2 if g["mechanizable"] else 1)),
                      "mechanizable": int(g["mechanizable"]), "hook_kind": g["hook_kind"],
                      "example": g["example"]})
    cands.sort(key=lambda c: -c["score"])
    cands = cands[:top]
    for c in cands:
        violations.upsert(conn, c)
    if conn is not None:
        conn.commit()
    return cands
