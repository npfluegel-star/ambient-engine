"""System status — capture counts, settings, connectors, Ollama, processes.

Used by `ambient status` (CLI) and the `/status` surface endpoint.
"""

from __future__ import annotations

import sqlite3
import subprocess

from ambient.config import EMBED_MODEL, REASON_MODEL, Settings, paths
from ambient.enrich import poller
from ambient.llm import ollama_client
from ambient.store import db


def _agent_running() -> bool:
    try:
        r = subprocess.run(["pgrep", "-f", "AmbientAgent"],
                           capture_output=True, timeout=2)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _vec_enabled(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'vec_events'"
    ).fetchone() is not None


def collect(conn: sqlite3.Connection) -> dict:
    by_type = {r["type"]: r["c"] for r in conn.execute(
        "SELECT type, COUNT(*) AS c FROM events GROUP BY type").fetchall()}
    last = conn.execute("SELECT MAX(ts) AS m FROM events").fetchone()["m"]
    apps = [r["app_name"] for r in conn.execute(
        "SELECT app_name, COUNT(*) c FROM events WHERE app_name IS NOT NULL "
        "GROUP BY app_name ORDER BY c DESC").fetchall()]
    s = Settings.load()
    return {
        "events": {"total": sum(by_type.values()), "by_type": by_type,
                   "last_capture": last},
        "coverage": {"distinct_apps": len(apps), "apps": apps[:25]},
        "catches": {
            "new": conn.execute(
                "SELECT COUNT(*) FROM catches WHERE status='new'").fetchone()[0],
            "total": conn.execute("SELECT COUNT(*) FROM catches").fetchone()[0],
        },
        "entities": conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0],
        "store": {
            "vec_enabled": _vec_enabled(conn),
            "encrypted": db.encryption_enabled(),
            "db_path": str(paths().db_path),
        },
        "settings": {
            "paused": s.paused, "redaction": s.redaction,
            "denylist": s.denylist_bundles,
            "text_retention_days": s.text_retention_days,
            "event_retention_days": s.event_retention_days,
        },
        "ollama": {"available": ollama_client.available(),
                   "embed_model": EMBED_MODEL, "reason_model": REASON_MODEL},
        "connectors": poller.status(),
        "agent_running": _agent_running(),
        "learning": _learning(conn),
        "today": _today_stats(conn),
    }


def _today_stats(conn: sqlite3.Connection) -> dict:
    from ambient.engine import daily_stats

    try:
        return daily_stats.get_day(conn)
    except Exception:  # noqa: BLE001 — status must never fail on the scorecard
        return {}


def _learning(conn: sqlite3.Connection) -> dict:
    from ambient.engine import learn

    s = learn.summary(conn)
    sess = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    labeled = conn.execute(
        "SELECT COUNT(*) FROM sessions WHERE action IS NOT NULL").fetchone()[0]
    return {"sessions": sess, "sessions_labeled": labeled,
            "catches_total": s["catches_total"], "catches_acted": s["catches_acted"],
            "precision_by_trigger": s["precision_by_trigger"], "tuning": s["tuning"]}
