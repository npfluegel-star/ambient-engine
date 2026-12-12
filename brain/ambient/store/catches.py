"""Catch repository: persist assembled context bundles, dedup by key."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

_INSERT = """
INSERT OR IGNORE INTO catches
    (catch_id, trigger, headline, entity_id, rationale, window_from, window_to,
     suggested_prompt, summary, payload, status, relevance, dedup_key)
VALUES
    (:catch_id, :trigger, :headline, :entity_id, :rationale, :window_from,
     :window_to, :suggested_prompt, :summary, :payload, 'new', :relevance, :dedup_key)
"""


def _twin_relevance(conn: sqlite3.Connection, bundle: dict[str, Any]) -> float | None:
    """Cold-start relevance from the twin's predict_relevance — gated on the twin having
    passed its eval, and fail-open (None if the twin is down or unproven)."""
    try:
        from ambient.engine import twineval
        if not twineval.is_promoted(conn):
            return None
        from ambient.llm import twin_client
        return twin_client.predict_relevance(
            bundle.get("trigger"), bundle.get("headline"), bundle.get("rationale"))
    except Exception:  # noqa: BLE001 — relevance is best-effort
        return None


def insert(conn: sqlite3.Connection, bundle: dict[str, Any],
           entity_id: int | None, dedup_key: str) -> str | None:
    """Insert a catch (scored once by the twin for relevance). Returns catch_id, or
    None if dedup_key already exists."""
    from ambient.engine import learn  # lazy import keeps the store layer light

    # Relevance = your REAL acted-rate for this trigger (data-grounded discrimination),
    # which always wins when there's enough history. On cold start (no history yet) the
    # twin's predict_relevance fills in — but ONLY once the twin has EARNED promotion on
    # the eval (twineval.is_promoted); otherwise NULL → treated as neutral, still notifies.
    prec = learn.precision(conn).get(bundle["trigger"], {})
    if prec.get("total", 0) >= learn.MIN_SAMPLES and prec.get("precision") is not None:
        relevance = round(prec["precision"], 3)
    else:
        relevance = _twin_relevance(conn, bundle)
    row = {
        "catch_id": bundle["catch_id"],
        "trigger": bundle["trigger"],
        "headline": bundle.get("headline"),
        "entity_id": entity_id,
        "rationale": bundle.get("rationale"),
        "window_from": (bundle.get("window") or {}).get("from"),
        "window_to": (bundle.get("window") or {}).get("to"),
        "suggested_prompt": bundle.get("suggested_prompt"),
        "summary": bundle.get("summary"),
        "payload": json.dumps(bundle),
        "relevance": relevance,  # None if twin is down → treated as neutral
        "dedup_key": dedup_key,
    }
    cur = conn.execute(_INSERT, row)
    return bundle["catch_id"] if cur.rowcount else None


def list_by_status(conn: sqlite3.Connection, status: str = "new",
                   limit: int = 20) -> list[sqlite3.Row]:
    # Rank by the twin's relevance (NULL = neutral 0.5), newest first within a tier.
    return conn.execute(
        "SELECT * FROM catches WHERE status = ? "
        "ORDER BY COALESCE(relevance, 0.5) DESC, created_at DESC LIMIT ?",
        (status, limit),
    ).fetchall()


def list_open(conn: sqlite3.Connection, status: str = "new",
              limit: int = 20) -> list[dict]:
    """Compact projection of the proposed-work queue (no heavy payload JSON) for the
    Twin Inbox — what interactive Claude needs to decide what to drain."""
    return [
        {"catch_id": r["catch_id"], "trigger": r["trigger"],
         "headline": r["headline"], "rationale": r["rationale"],
         "suggested_prompt": r["suggested_prompt"], "relevance": r["relevance"],
         "created_at": r["created_at"]}
        for r in list_by_status(conn, status, limit)
    ]


def set_status(conn: sqlite3.Connection, catch_id: str, status: str) -> bool:
    cur = conn.execute(
        "UPDATE catches SET status = ? WHERE catch_id = ?", (status, catch_id)
    )
    return cur.rowcount > 0


def grade(conn: sqlite3.Connection, catch_id: str, status: str,
          note: str | None = None) -> bool:
    """Set status + an optional 👎 note (why it wasn't useful) in one shot."""
    cur = conn.execute(
        "UPDATE catches SET status = ?, feedback = COALESCE(?, feedback) "
        "WHERE catch_id = ?", (status, (note or None), catch_id))
    return cur.rowcount > 0
