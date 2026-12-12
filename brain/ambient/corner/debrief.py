"""The Corner — session-end debrief (Ship 1).

Given a finished session: classify every technique, advance reach-state, and deliver **one**
reach (the highest-rung unmuted miss — never a pile-up). Silent "good" outcomes still
advance internalization, so techniques can fade even on sessions we say nothing about.

Idempotent: a session is processed once (Stop hooks can fire repeatedly).
"""

from __future__ import annotations

from .detectors import detect
from .outcomes import outcomes
from .playbook import PLAYBOOK
from .reach import advance
from .state import CornerState, is_muted, load_mute


def _pick(candidates: list[str]) -> str:
    # highest rung first (push toward 5-6), live-tier as the tiebreak, then name.
    return max(candidates,
               key=lambda n: (PLAYBOOK[n].rung, PLAYBOOK[n].tier == "live", n))


def _render(name: str, delivery: str, evidence: str) -> str:
    t = PLAYBOOK[name]
    body = (t.reveal if delivery == "reveal" else t.reach).format(evidence=evidence)
    tag = "first look" if delivery == "reveal" else "reach for it"
    return (f"🥊 **The Corner** — {name} · rung {t.rung} · _{tag}_\n\n{body}\n\n"
            f"_Not useful? `corner mute {name}`. Shipping? `corner off`._")


def process_session(session, store: CornerState, mute: dict | None = None) -> str | None:
    """Returns the debrief markdown (one reach) or None if the Corner stays quiet."""
    if store.is_processed(session.session_id):
        return None

    mute = mute if mute is not None else load_mute()
    signals = {s.technique: s for s in detect(session)}   # misses, with evidence
    outs = outcomes(session)                              # miss | good | na per technique

    deliverable = [n for n in signals if n in PLAYBOOK and not is_muted(n, mute)
                   and not store.live_fired(session.session_id, n)]
    pick = _pick(deliverable) if deliverable else None

    message = None
    for name in PLAYBOOK:
        # a technique already coached LIVE this session was handled + advanced there.
        if store.live_fired(session.session_id, name):
            continue
        out = outs.get(name, "na")
        cur = store.get(name)
        if name == pick:
            dec = advance(cur, "miss")
            store.put(name, state=dec.state, exposures=dec.exposures,
                      reaches=dec.reaches, good_streak=dec.good_streak)
            store.log_fire(session.session_id, name, "miss", dec.delivery)
            message = _render(name, dec.delivery, signals[name].evidence)
        elif out == "good":
            dec = advance(cur, "good")
            store.put(name, state=dec.state, exposures=dec.exposures,
                      reaches=dec.reaches, good_streak=dec.good_streak)
            store.log_fire(session.session_id, name, "good", "silent")
        elif out == "miss":
            # a real miss we chose not to voice this session (one reach per session).
            store.log_fire(session.session_id, name, "miss", "deferred")

    store.mark_processed(session.session_id)
    return message


def debrief_path(transcript_path: str, db_path=None) -> str | None:
    """Convenience for the brain endpoint: parse a transcript and debrief it."""
    from .parse import parse_session
    session = parse_session(transcript_path)
    if session.is_sidechain:
        return None  # never coach a spawned subagent transcript
    store = CornerState(db_path)
    try:
        return process_session(session, store)
    finally:
        store.close()
