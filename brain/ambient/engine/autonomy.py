"""Autonomy ladder — the twin earns graduated, reversible trust.

The twin may do MORE than propose, but only as it EARNS it. `trust_rung()` computes how
much autonomy the twin has earned from real metrics (eval win-rate, per-trigger precision,
acted-rate, distill depth), guarded by minimum-evidence floors. The EFFECTIVE rung is
`min(earned, the user's ceiling)` and is 0 unless he explicitly enables it.

Each rung unlocks one class of LOW-RISK INTERNAL action on the `catches` table only —
re-rank, pre-stage a draft, dismiss obvious noise. **No rung ever writes to an external
system**: by construction the brain makes no external writes, and every action here is a
single `catches` mutation that is logged to `autonomy_log` with the prior value as an undo
handle. The user can review + reverse anything; undoing penalizes the twin's trust.
"""

from __future__ import annotations

import json
import sqlite3

from ambient.engine import learn

# Minimum-evidence floors (mirror learn.MIN_SAMPLES) — never grant autonomy on thin data.
MIN_RESOLVED = 20            # baseline resolved catches before ANY autonomy
RUNG1_ACTED_RATE = 0.40      # auto-prioritize
RUNG2_ACTED_RATE = 0.50      # + pre-stage drafts (also requires twin promoted)
RUNG3_ACTED_RATE = 0.55      # + auto-dismiss noise
RUNG3_DISTILL_MIN = 50       # corpus depth before the suppression rung
DISMISS_FLOOR = 0.15         # auto-dismiss only catches ranked far below useful
RECENT_WINDOW = 20           # window for the undo-penalty
# Earned-rung acted-rate is measured over the most-recent N resolved catches, NOT all-time: the all-time rate is
# drowned by ancient pre-fix noise, so no catch-precision fix could ever move the gate. A recent window reflects the
# CURRENT catch quality (post-fix), so improvements actually earn trust. >= MIN_RESOLVED still required WITHIN the
# window, so it can never earn on thin recent data.
ACTED_RATE_WINDOW = 100
UNDO_PENALTY_RATE = 0.20     # >this fraction of recent actions undone → drop a rung

_META_KEY = "autonomy"


# ── state (meta) ─────────────────────────────────────────────────────────────────
def _save_state(conn: sqlite3.Connection, state: dict) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_META_KEY, json.dumps(state)))


def get_state(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (_META_KEY,)).fetchone()
    try:
        return json.loads(row["value"]) if row else {}
    except (json.JSONDecodeError, TypeError):
        return {}


# ── trust computation ────────────────────────────────────────────────────────────
def _recent_undo_rate(conn: sqlite3.Connection) -> float:
    rows = conn.execute(
        "SELECT undone FROM autonomy_log ORDER BY id DESC LIMIT ?", (RECENT_WINDOW,)
    ).fetchall()
    if not rows:
        return 0.0
    return sum(r["undone"] for r in rows) / len(rows)


def trust_rung(conn: sqlite3.Connection) -> int:
    """How much autonomy the twin has EARNED (0–3), from real outcomes. Conservative:
    every step needs more evidence than the last, and a high recent-undo rate drops it."""
    from ambient.engine import twineval

    prec = learn.precision(conn, recent_n=ACTED_RATE_WINDOW)   # recent window, not all-time (fixes must be able to move it)
    resolved = sum(p["total"] for p in prec.values())
    acted = sum(p["acted"] for p in prec.values())
    acted_rate = (acted / resolved) if resolved else 0.0
    if resolved < MIN_RESOLVED:                                 # >= 20 resolved WITHIN the window — never earn on thin recent data
        return 0

    rung = 0
    if acted_rate >= RUNG1_ACTED_RATE:
        rung = 1
    if rung >= 1 and twineval.is_promoted(conn) and acted_rate >= RUNG2_ACTED_RATE:
        rung = 2
    if (rung >= 2 and acted_rate >= RUNG3_ACTED_RATE
            and learn.distill_summary(conn).get("total", 0) >= RUNG3_DISTILL_MIN):
        rung = 3
    if _recent_undo_rate(conn) > UNDO_PENALTY_RATE:   # the twin overreached lately
        rung = max(0, rung - 1)
    return rung


def effective_rung(conn: sqlite3.Connection, settings) -> int:
    """What the twin is ACTUALLY allowed to do = min(earned, the user's ceiling), 0 if off."""
    if not getattr(settings, "autonomy_enabled", False):
        return 0
    return max(0, min(trust_rung(conn), int(getattr(settings, "autonomy_ceiling", 0))))


# ── actions (all internal catches mutations, each logged with an undo handle) ──────
def _log(conn: sqlite3.Connection, rung: int, catch_id: str, action: str,
         reason: str, prev_value: dict) -> int:
    cur = conn.execute(
        "INSERT INTO autonomy_log(rung, catch_id, action, reason, prev_value) "
        "VALUES (?,?,?,?,?)", (rung, catch_id, action, reason, json.dumps(prev_value)))
    return cur.lastrowid


def _auto_prioritize(conn: sqlite3.Connection, rung: int) -> list[dict]:
    """Rung 1: fill `relevance` for cold-start (NULL) new catches from that trigger's real
    precision, so list_by_status ranks them instead of defaulting to neutral. Nothing hidden."""
    prec = learn.precision(conn)
    out: list[dict] = []
    for r in conn.execute(
        "SELECT catch_id, trigger FROM catches WHERE status='new' AND relevance IS NULL"
    ).fetchall():
        p = prec.get(r["trigger"], {})
        if p.get("total", 0) >= learn.MIN_SAMPLES and p.get("precision") is not None:
            rel = round(p["precision"], 3)
            conn.execute("UPDATE catches SET relevance=? WHERE catch_id=?",
                         (rel, r["catch_id"]))
            lid = _log(conn, rung, r["catch_id"], "prioritize",
                       f"relevance←{rel} from {r['trigger']} precision",
                       {"relevance": None})
            out.append({"log_id": lid, "catch_id": r["catch_id"], "action": "prioritize"})
    return out


def _auto_prestage(conn: sqlite3.Connection, rung: int) -> list[dict]:
    """Rung 2: eagerly draft a CRM-note for entity catches that lack a staged draft, so the
    work is one-click-ready. Additive (payload only), nothing hidden, NO external write."""
    from ambient.engine import affinity_draft

    out: list[dict] = []
    for r in conn.execute(
        "SELECT catch_id, payload FROM catches WHERE status='new' AND entity_id IS NOT NULL"
    ).fetchall():
        try:
            payload = json.loads(r["payload"])
        except (json.JSONDecodeError, TypeError):
            continue
        entity = payload.get("entity")
        if not entity or payload.get("staged_draft"):
            continue
        note = affinity_draft.draft_note(conn, entity, payload.get("headline"), [])
        if not note:
            continue
        payload["staged_draft"] = note
        conn.execute("UPDATE catches SET payload=? WHERE catch_id=?",
                     (json.dumps(payload), r["catch_id"]))
        lid = _log(conn, rung, r["catch_id"], "prestage",
                   f"staged a draft for {entity}", {"staged_draft": None})
        out.append({"log_id": lid, "catch_id": r["catch_id"], "action": "prestage"})
    return out


def _auto_dismiss(conn: sqlite3.Connection, rung: int) -> list[dict]:
    """Rung 3 (boldest — the only rung that SUPPRESSES): dismiss new catches ranked far
    below useful. Dismissed catches stay visible in the menu; undo restores 'new'."""
    out: list[dict] = []
    for r in conn.execute(
        "SELECT catch_id, relevance FROM catches "
        "WHERE status='new' AND relevance IS NOT NULL AND relevance < ?", (DISMISS_FLOOR,)
    ).fetchall():
        conn.execute("UPDATE catches SET status='dismissed' WHERE catch_id=?",
                     (r["catch_id"],))
        lid = _log(conn, rung, r["catch_id"], "dismiss",
                   f"relevance {r['relevance']} < floor {DISMISS_FLOOR}", {"status": "new"})
        out.append({"log_id": lid, "catch_id": r["catch_id"], "action": "dismiss"})
    return out


def run_pass(conn: sqlite3.Connection, settings) -> list[dict]:
    """Perform every action the EFFECTIVE rung allows. Returns the list of actions taken
    (empty at rung 0 = propose-only). Cumulative: rung N includes all lower rungs."""
    rung = effective_rung(conn, settings)
    _save_state(conn, {"earned": trust_rung(conn), "ceiling": int(
        getattr(settings, "autonomy_ceiling", 0)), "effective": rung})
    if rung <= 0:
        conn.commit()
        return []
    actions: list[dict] = []
    if rung >= 1:
        actions += _auto_prioritize(conn, rung)
    if rung >= 2:
        actions += _auto_prestage(conn, rung)
    if rung >= 3:
        actions += _auto_dismiss(conn, rung)
    conn.commit()
    return actions


# ── review + undo ────────────────────────────────────────────────────────────────
def undo(conn: sqlite3.Connection, log_id: int) -> bool:
    """Reverse one autonomous action by writing its prev_value back. Marks it undone (a
    negative signal that feeds trust_rung's penalty + re-surfaces a wrongly-dismissed catch)."""
    row = conn.execute(
        "SELECT catch_id, action, prev_value, undone FROM autonomy_log WHERE id=?",
        (log_id,)).fetchone()
    if row is None or row["undone"]:
        return False
    try:
        prev = json.loads(row["prev_value"] or "{}")
    except (json.JSONDecodeError, TypeError):
        prev = {}
    cid = row["catch_id"]
    if row["action"] == "prioritize":
        conn.execute("UPDATE catches SET relevance=? WHERE catch_id=?",
                     (prev.get("relevance"), cid))
    elif row["action"] == "dismiss":
        conn.execute("UPDATE catches SET status=? WHERE catch_id=?",
                     (prev.get("status", "new"), cid))
    elif row["action"] == "prestage":
        r = conn.execute("SELECT payload FROM catches WHERE catch_id=?", (cid,)).fetchone()
        if r:
            try:
                payload = json.loads(r["payload"])
                payload.pop("staged_draft", None)
                conn.execute("UPDATE catches SET payload=? WHERE catch_id=?",
                             (json.dumps(payload), cid))
            except (json.JSONDecodeError, TypeError):
                pass
    conn.execute("UPDATE autonomy_log SET undone=1 WHERE id=?", (log_id,))
    conn.commit()
    return True


def recent(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    return [
        {"log_id": r["id"], "ts": r["ts"], "rung": r["rung"], "catch_id": r["catch_id"],
         "action": r["action"], "reason": r["reason"], "undone": bool(r["undone"])}
        for r in conn.execute(
            "SELECT id, ts, rung, catch_id, action, reason, undone FROM autonomy_log "
            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    ]


def summary(conn: sqlite3.Connection) -> dict:
    total = conn.execute("SELECT COUNT(*) FROM autonomy_log").fetchone()[0]
    undone = conn.execute("SELECT COUNT(*) FROM autonomy_log WHERE undone=1").fetchone()[0]
    return {"earned_rung": trust_rung(conn), "state": get_state(conn),
            "actions_total": total, "actions_undone": undone,
            "recent_undo_rate": round(_recent_undo_rate(conn), 3),
            "recent": recent(conn, 10)}
