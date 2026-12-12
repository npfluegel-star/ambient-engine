"""Learning flywheel — outcomes tune the system.

Catches accrue outcomes (acted = useful, ignored/dismissed = noise). From those
we compute per-trigger precision and nudge each trigger's sensitivity within
bounds: noisy types get less sensitive, useful ones stay/loosen. The trainer
(thresholds) improves from the output's reception. Tuning lives in `meta`.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import timedelta

from ambient.store import queries as q

EXPIRE_HOURS = 6          # surfaced/new catch with no action => ignored
MIN_SAMPLES = 5           # don't tune a trigger until this many resolved catches
SENS_FLOOR, SENS_CEIL = 0.3, 1.0
_TUNING_KEY = "tuning"

# The v2 trigger taxonomy (8 high-signal triggers; see docs/CATCH-REDESIGN.md).
# `precision`/`quality` still aggregate over WHATEVER triggers appear in the DB,
# so historical v1 catches keep contributing to their own retirement.
TRIGGERS = ["meeting_prep", "daily_briefing", "daily_review", "weekly_review",
            "follow_up", "relationship_drift", "owed_reply", "decision_review"]

# --- Weighted grading model (v2) -------------------------------------------
# v1 graded on raw acted-rate and auto-expired anything untouched in 6h to
# 'ignored', which crushed glanceable digests (you READ them without clicking).
# v2 separates the signals by strength:
#   acted     = +1.0  strong positive — you engaged.
#   dismissed = -1.0  strong negative — you actively rejected it (👎 = gold).
#   ignored   = -0.25 weak negative — auto-expired; absence of a click is not
#               proof of noise, so it barely moves the score.
# quality = clamp01( (acted - DISMISS_W*dismissed - IGNORE_W*ignored) / total ).
DISMISS_W = 1.0
IGNORE_W = 0.25
QUALITY_LOW = 0.15        # below this a trigger is noise -> tighten sensitivity
QUALITY_HIGH = 0.40       # above this it's earning its place -> loosen toward 1


def get_tuning(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (_TUNING_KEY,)).fetchone()
    base = {t: 1.0 for t in TRIGGERS}
    if row:
        try:
            base.update(json.loads(row["value"]))
        except (json.JSONDecodeError, TypeError):
            pass
    return base


def sensitivity(conn: sqlite3.Connection, trigger: str) -> float:
    return get_tuning(conn).get(trigger, 1.0)


def _save_tuning(conn: sqlite3.Connection, tuning: dict) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (_TUNING_KEY, json.dumps(tuning)))


def expire_catches(conn: sqlite3.Connection) -> int:
    # Only 'new'/'surfaced' expire to 'ignored'. NOTE (P3a): 'dispatch_failed'
    # catches are deliberately NOT swept here — a catch hermes couldn't create a
    # task for is not user-ignored noise, and flipping it to 'ignored' would poison
    # the precision/quality flywheel (it feeds _outcomes below) by desensitising a
    # trigger for a reason the user never caused. 'dispatched' is likewise excluded.
    cut = q.iso_z(q.utc_now() - timedelta(hours=EXPIRE_HOURS))
    cur = conn.execute(
        "UPDATE catches SET status = 'ignored' "
        "WHERE status IN ('new', 'surfaced') AND created_at < ?", (cut,))
    return cur.rowcount


def _outcomes(conn: sqlite3.Connection, recent_n: int | None = None) -> dict:
    """Per-trigger raw outcome counts over resolved catches. `recent_n` counts only the most-recent N resolved
    catches (by created_at) — a RECENT window: it reflects CURRENT catch quality instead of being drowned by ancient
    pre-fix noise, which is what lets a trigger-precision fix actually move the earned-autonomy gate. Default None =
    all-time (unchanged for every existing caller — cold-start relevance + human metrics stay stable)."""
    agg: dict = defaultdict(lambda: {"acted": 0, "ignored": 0, "dismissed": 0})
    if recent_n is None:
        for r in conn.execute(
            "SELECT trigger, status, COUNT(*) c FROM catches "
            "WHERE status IN ('acted','ignored','dismissed') GROUP BY trigger, status"
        ).fetchall():
            agg[r["trigger"]][r["status"]] += r["c"]
    else:
        for r in conn.execute(
            "SELECT trigger, status FROM catches WHERE status IN ('acted','ignored','dismissed') "
            "ORDER BY created_at DESC LIMIT ?", (max(0, recent_n),)
        ).fetchall():
            agg[r["trigger"]][r["status"]] += 1
    return agg


def precision(conn: sqlite3.Connection, recent_n: int | None = None) -> dict:
    """Per-trigger {acted, total, precision} — the raw acted-rate. Kept as the
    cold-start relevance signal (catches.insert) and a human-readable metric.
    `recent_n` restricts to the most-recent N resolved catches (see _outcomes)."""
    out = {}
    for trig, a in _outcomes(conn, recent_n).items():
        total = a["acted"] + a["ignored"] + a["dismissed"]
        out[trig] = {"acted": a["acted"], "total": total,
                     "precision": round(a["acted"] / total, 3) if total else None}
    return out


def quality(conn: sqlite3.Connection) -> dict:
    """Per-trigger weighted quality — the v2 grading signal that drives tuning.
    Distinguishes an active 👎 (dismissed) from a passive non-click (ignored)."""
    out = {}
    for trig, a in _outcomes(conn).items():
        total = a["acted"] + a["ignored"] + a["dismissed"]
        if not total:
            out[trig] = {**a, "total": 0, "quality": None}
            continue
        raw = (a["acted"] - DISMISS_W * a["dismissed"] - IGNORE_W * a["ignored"]) / total
        out[trig] = {**a, "total": total,
                     "quality": round(max(0.0, min(1.0, raw)), 3)}
    return out


def update_tuning(conn: sqlite3.Connection) -> dict:
    """Nudge each trigger's sensitivity from its weighted quality. Bounded +
    reversible: noisy triggers tighten, earners loosen toward 1."""
    tuning = get_tuning(conn)
    for trig, qd in quality(conn).items():
        if qd["total"] < MIN_SAMPLES or qd["quality"] is None:
            continue
        s = tuning.get(trig, 1.0)
        if qd["quality"] < QUALITY_LOW:
            s = max(SENS_FLOOR, round(s * 0.8, 3))      # noisy -> less sensitive
        elif qd["quality"] > QUALITY_HIGH:
            s = min(SENS_CEIL, round(s * 1.1, 3))       # earning -> loosen toward 1
        tuning[trig] = s
    _save_tuning(conn, tuning)
    return tuning


def export_training(conn: sqlite3.Connection, path) -> int:
    """Write a JSONL training corpus (the fine-tuning seam). Returns row count.

    Two record kinds a later LoRA phase can consume:
      - session: app + on-screen context -> the action label (behavior modeling).
      - catch:   trigger + context -> outcome (acted/ignored) (relevance learning).
    """
    n = 0
    with open(path, "w", encoding="utf-8") as f:
        # Work-only corpus: never train the "you" model on personal/couch time
        # (YouTube, Hulu…) or raw meeting time — that's not your work voice.
        for r in conn.execute(
            "SELECT app_name, sample_text, action, weekday, hour FROM sessions "
            "WHERE action IS NOT NULL "
            "AND (category IS NULL OR category NOT IN ('personal','meetings'))"
        ).fetchall():
            f.write(json.dumps({
                "kind": "session",
                "input": {"app": r["app_name"], "context": r["sample_text"],
                          "weekday": r["weekday"], "hour": r["hour"]},
                "label": {"action": r["action"]},
            }) + "\n")
            n += 1
        for r in conn.execute(
            "SELECT trigger, headline, rationale, status, feedback FROM catches "
            "WHERE status IN ('acted','ignored','dismissed')"
        ).fetchall():
            f.write(json.dumps({
                "kind": "catch",
                "input": {"trigger": r["trigger"], "headline": r["headline"],
                          "rationale": r["rationale"]},
                "label": {"useful": r["status"] == "acted", "outcome": r["status"],
                          "why_not": r["feedback"]},  # the 👎 note — gold for tuning
            }) + "\n")
            n += 1
        # Prompt outcomes: teach the twin which of YOUR prompts land clean results.
        from ambient.engine import prompts as prompts_engine
        for r in conn.execute(
            "SELECT text, edits_after, commands_after, errors_after, corrected "
            "FROM code_prompts WHERE text IS NOT NULL AND length(text) > 8"
        ).fetchall():
            p = dict(r)
            f.write(json.dumps({
                "kind": "prompt",
                "input": {"prompt": p["text"], "features": prompts_engine.features(p["text"])},
                "label": {"effective": prompts_engine._effective(p),
                          "edits": p["edits_after"], "corrected": bool(p["corrected"])},
            }) + "\n")
            n += 1
        # Distillation pairs: teach the small twin to MATCH the big model / Claude on
        # the user's recurring tasks (task -> approved output).
        for r in conn.execute(
            "SELECT task, output, source FROM distill"
        ).fetchall():
            f.write(json.dumps({
                "kind": "distill",
                "input": {"task": r["task"], "source": r["source"]},
                "label": {"output": r["output"]},
            }) + "\n")
            n += 1
        # Driving-style training set: teach the Phase-3 style-reward-model THE USER'S grading function
        # — a candidate's grounded evidence features -> endorse/reject. Each row is tagged with
        # provenance + confidence: gold (his verdicts, 1.0 — the ONLY eval rows), weak (labeling
        # functions over ungraded candidates, <1.0), synthetic (near-miss regularizer, low; never
        # gold, never eval). The gold verdicts are still the sole human-supervised signal.
        try:
            from ambient.drive import labels as _labels
            style_train = _labels.training_set(conn)
        except Exception:  # noqa: BLE001 — style tables absent / DB shape → skip
            style_train = []
        for r in style_train:
            fd = r["features"]
            f.write(json.dumps({
                "kind": "style",
                "input": {"signature": r.get("signature"),
                          "consistency": fd.get("consistency"), "effectiveness": fd.get("effectiveness"),
                          "frequency": fd.get("frequency"), "applicable_n": fd.get("applicable_n"),
                          "source": fd.get("source"), "kind": fd.get("kind"), "rung": fd.get("rung")},
                "label": {"accepted": bool(r["label"]),
                          "confidence": r["weight"], "provenance": r["provenance"]},
            }) + "\n")
            n += 1
    return n


def summary(conn: sqlite3.Connection) -> dict:
    total = conn.execute("SELECT COUNT(*) FROM catches").fetchone()[0]
    acted = conn.execute("SELECT COUNT(*) FROM catches WHERE status='acted'").fetchone()[0]
    return {"catches_total": total, "catches_acted": acted,
            "precision_by_trigger": precision(conn),
            "quality_by_trigger": quality(conn), "tuning": get_tuning(conn)}


def distill_summary(conn: sqlite3.Connection) -> dict:
    """Is the teacher corpus actually growing? Totals by source + recent sample."""
    from ambient.engine import twineval
    from ambient.store import distill

    pairs = distill.all_pairs(conn)
    by_source: dict[str, int] = {}
    for r in pairs:
        by_source[r["source"]] = by_source.get(r["source"], 0) + 1
    return {
        "total": len(pairs),
        "by_source": by_source,
        "newest": pairs[0]["created_at"] if pairs else None,
        "recent_tasks": [r["task"] for r in pairs[:5]],
        "twin_eval": twineval.get_eval(conn),
        "twin_promoted": twineval.is_promoted(conn),
    }
