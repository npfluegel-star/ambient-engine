"""Sharpen engine (Pillar 4) — manufacture the next deliberate-practice REP from the user's decision history.

Prefers a `judgment_compare` rep (a certified judgment's chosen-vs-rejected, shown UNLABELED — comparison is
where taste is forged), and falls back to an `episode_predict` rep (predict the user's own reaction to a prior
action). One un-answered rep at a time (never pile up). Model-free. The chosen side is shuffled RANDOMLY (the
answer must not be derivable from source_ref or option order); the withheld `actual` column is the only truth.
Empty-safe (returns None when there's nothing un-repped to draw from).
"""

from __future__ import annotations

import json
import random
import re
import sqlite3

from ambient.store import sharpen

_INTERVENTION = {"redline", "rebuild", "pivot", "correct"}
# an episode is a usable rep only if its prior_action is a real ACTION, not an error/log line or a stub
_NOISE = re.compile(r"error|exception|traceback|failedto|unable to connect|socket|\bECONN|timed out", re.I)


def _usable_prior(prior_action: str | None) -> bool:
    t = (prior_action or "").strip()
    return 25 <= len(t) <= 2000 and not _NOISE.search(t)


def _build_judgment_rep(conn: sqlite3.Connection) -> int | None:
    """A certified judgment with a real fork (non-empty rejected), not yet repped → a comparison rep."""
    row = conn.execute(
        "SELECT id, context, steer, rejected FROM judgments "
        "WHERE status='certified' AND rejected IS NOT NULL AND TRIM(rejected) != '' "
        "AND ('j:' || id) NOT IN (SELECT source_ref FROM sharpen_reps) ORDER BY id LIMIT 1").fetchone()
    if not row:
        return None
    jid, context, chosen, rejected = row
    # RANDOM which side is the chosen one — must NOT be derivable from anything shown (source_ref "j:{id}" is
    # returned to the caller, so an id-parity scheme would leak the answer). The withheld `actual` is the only truth.
    a_is_chosen = random.choice([True, False])
    option_a, option_b = (chosen, rejected) if a_is_chosen else (rejected, chosen)
    presented = json.dumps({
        "kind": "judgment_compare",
        "context": context or "(no situation recorded)",
        "prompt": "Which approach is stronger here, and WHY? Answer 'A' or 'B' + your reasoning.",
        "option_a": option_a, "option_b": option_b})
    return sharpen.create_rep(conn, {"source_kind": "judgment_compare", "source_ref": f"j:{jid}",
                                     "presented": presented, "actual": "A" if a_is_chosen else "B"})


def _build_episode_rep(conn: sqlite3.Connection) -> int | None:
    """A drive_episode → predict the user's call. Draws BOTH interventions (actual = the class) AND non-intervention
    turns (actual = "accept") so "accept" is a genuinely winnable answer — the rep tests the real intervene-vs-
    accept call, not just which intervention. Scans for a usable (non-error, real-action) prior_action."""
    row = None
    for cand in conn.execute(
            "SELECT ts, situation, prior_action, action_class FROM drive_episodes "
            "WHERE action_class IS NOT NULL AND ('e:' || ts) NOT IN (SELECT source_ref FROM sharpen_reps) "
            "ORDER BY ts LIMIT 80").fetchall():
        if _usable_prior(cand[2]):
            row = cand
            break
    if not row:
        return None
    ts, situation, prior_action, action_class = row
    actual = action_class if action_class in _INTERVENTION else "accept"
    presented = json.dumps({
        "kind": "episode_predict",
        "situation": situation or "(no situation)",
        "prior_action": (prior_action or "")[:600],
        "prompt": "Predict your call on this: one of redline | rebuild | pivot | correct | accept."})
    return sharpen.create_rep(conn, {"source_kind": "episode_predict", "source_ref": f"e:{ts}",
                                     "presented": presented, "actual": actual})


def next_rep(conn: sqlite3.Connection) -> dict | None:
    """The next rep for the user (presented payload, answer WITHHELD). Returns an existing un-answered rep if one is
    open (don't pile up), else builds a fresh one (judgment_compare preferred, episode_predict fallback)."""
    sharpen.ensure(conn)
    open_rep = sharpen.pending(conn)
    if open_rep:
        return open_rep
    if _build_judgment_rep(conn) is None:
        _build_episode_rep(conn)
    return sharpen.pending(conn)
