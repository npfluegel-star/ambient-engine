"""Owed-reply state — per contact, last inbound vs last outbound across channels.

STRICTLY READ-ONLY: SELECTs `comms` + `contacts` only. The only write in this feature is a
propose-only catch by triggers.scan_owed_reply (gated OFF by Settings.comms_radar). Excludes
the user himself; surfaces anyone (personal or professional) who messaged and hasn't heard back.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict

from ambient.config import OWNER_EMAILS, OWNER_PHONES


MIN_MESSAGES = 2     # skip pure one-offs / spam texts (a real back-and-forth, not a stranger)


def _owner_keys() -> set[str]:
    keys = {e.strip().lower() for e in OWNER_EMAILS}
    from ambient.store.comms import norm_phone
    keys |= {norm_phone(p) for p in OWNER_PHONES if p}
    return keys


def _display_name(key: str, resolved: str | None) -> str:
    """Prefer the macOS-Contacts name; for emails with no contact, derive a readable name
    from the local part (jane.doe@x.com -> Jane Doe); else the raw key."""
    if resolved:
        return resolved
    if "@" in key:
        local = key.split("@", 1)[0]
        if any(c.isalpha() for c in local):
            return local.replace(".", " ").replace("_", " ").replace("-", " ").title()
    return key


def owed_states(conn: sqlite3.Connection, min_messages: int = MIN_MESSAGES) -> dict:
    """Per contact where your last inbound is newer than your last outbound (a reply on
    EITHER channel clears it), with enough back-and-forth to be a real relationship.
    Returns {contact_key: {name, kind, last_in, last_out, messages}}."""
    owners = _owner_keys()
    rows = conn.execute(
        "SELECT c.contact_key, c.direction, c.last_ts, c.msg_count, ct.display_name "
        "FROM comms c LEFT JOIN contacts ct ON ct.contact_key = c.contact_key").fetchall()
    agg: dict[str, dict] = defaultdict(
        lambda: {"in": None, "out": None, "name": None, "n": 0})
    for r in rows:
        a = agg[r["contact_key"]]
        a["name"] = a["name"] or r["display_name"]
        a["n"] += r["msg_count"] or 0
        d = r["direction"]
        if r["last_ts"] and (a[d] is None or r["last_ts"] > a[d]):
            a[d] = r["last_ts"]

    out: dict[str, dict] = {}
    for key, a in agg.items():
        if not a["in"] or key in owners or a["n"] < min_messages:
            continue
        kind = "email" if "@" in key else "phone"
        # A text from a phone number you never saved isn't a relationship you "owe" — drop
        # unknown numbers (the biggest noise source). Emails are kept (name derived).
        if kind == "phone" and not a["name"]:
            continue
        if a["out"] is None or a["in"] > a["out"]:        # they spoke last → you owe a reply
            out[key] = {"contact_key": key, "kind": kind,
                        "name": _display_name(key, a["name"]),
                        "last_in": a["in"], "last_out": a["out"], "messages": a["n"]}
    return out
