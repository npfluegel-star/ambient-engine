"""Comms metadata ingest (Phase B) — READ-ONLY of the user's OWN iMessage / email / Contacts.

Gated OFF by Settings.comms_radar (the caller checks): with it off, none of these databases
are ever copied or read. Stores ONLY metadata (handle, channel, direction, last timestamp,
count) — NEVER message bodies. Every ingester is fail-safe (returns 0 on any error / without
Full Disk Access) and copies locked sqlite DBs to temp before reading (never touches the
source). The brain proposes a draft on the back of this; it never sends.
"""

from __future__ import annotations

import datetime
import email
import re
import shutil
import sqlite3
from email import policy
from email.utils import parsedate_to_datetime
from pathlib import Path

from ambient.enrich.voice import _copy_locked_db
from ambient.store import comms as cs
from ambient.store import queries as q

HOME = Path.home()
_APPLE_EPOCH = 978307200  # 2001-01-01 in unix seconds
_MAIL_FILE_CAP = 6000     # parse the most-recent N .emlx (bounds a huge Mail store)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def _apple_iso(ns) -> str | None:
    if not ns:
        return None
    dt = datetime.datetime.fromtimestamp(ns / 1e9 + _APPLE_EPOCH, datetime.timezone.utc)
    return q.iso_z(dt)                       # canonical UTC ISO-Z (consistent w/ the store)


def _date_iso(hdr: str | None) -> str | None:
    try:
        dt = parsedate_to_datetime(hdr) if hdr else None
        return q.iso_z(dt) if dt else None
    except (TypeError, ValueError):
        return None


def ingest_imessage_meta(conn: sqlite3.Connection) -> int:
    """Per-contact iMessage cadence (no bodies) from chat.db: last in/out + counts."""
    src = HOME / "Library" / "Messages" / "chat.db"
    if not src.exists():
        return 0
    tmp = _copy_locked_db(src)
    if not tmp:
        return 0
    try:
        mc = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
        rows = mc.execute(
            "SELECT h.id AS handle, m.is_from_me AS me, MAX(m.date) AS last, COUNT(*) AS n "
            "FROM message m JOIN handle h ON m.handle_id = h.ROWID "
            "WHERE h.id IS NOT NULL GROUP BY h.id, m.is_from_me").fetchall()
        mc.close()
    except sqlite3.Error:
        return 0
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)
    n = 0
    for handle, me, last, cnt in rows:
        key = cs.contact_key(handle)
        if not key:
            continue
        cs.upsert_contact(conn, key, "email" if "@" in key else "phone")
        cs.set_cadence(conn, key, "imessage", "out" if me else "in", _apple_iso(last), cnt)
        n += 1
    conn.commit()
    return n


def _addrs(hdr: str | None) -> list[str]:
    return [a.lower() for a in _EMAIL_RE.findall(hdr or "")]


def ingest_mail_meta(conn: sqlite3.Connection) -> int:
    """Per-sender/recipient email cadence (headers only) from Apple Mail Sent + Inbox."""
    from ambient.engine import people

    root = HOME / "Library" / "Mail"
    if not root.exists():
        return 0
    try:
        paths = sorted((p for p in root.rglob("*.emlx")),
                       key=lambda p: p.stat().st_mtime, reverse=True)[:_MAIL_FILE_CAP]
    except OSError:
        return 0
    cad: dict[tuple[str, str], list] = {}   # (email, direction) -> [last_ts, count]
    for p in paths:
        s = str(p)
        if "Sent" in s:
            direction = "out"
        elif "inbox" in s.lower():
            direction = "in"
        else:
            continue
        try:
            raw = p.read_bytes()
            nl = raw.find(b"\n")
            cnt = int(raw[:nl])
            msg = email.message_from_bytes(raw[nl + 1:nl + 1 + cnt], policy=policy.default)
        except (OSError, ValueError, IndexError):
            continue
        if direction == "in" and (msg["List-Unsubscribe"] or msg["Auto-Submitted"]):
            continue                                     # newsletters / automated → skip
        ts = _date_iso(msg["Date"])
        addrs = _addrs(msg["From"]) if direction == "in" else (
            _addrs(msg["To"]) + _addrs(msg["Cc"]))
        for a in addrs:
            if people.is_bot(a):
                continue
            cur = cad.get((a, direction))
            if cur is None:
                cad[(a, direction)] = [ts, 1]
            else:
                cur[1] += 1
                if ts and (cur[0] is None or ts > cur[0]):
                    cur[0] = ts
    for (a, direction), (ts, cnt) in cad.items():
        cs.upsert_contact(conn, a, "email")
        cs.set_cadence(conn, a, "email", direction, ts, cnt)
    conn.commit()
    return len(cad)


def resolve_contacts(conn: sqlite3.Connection) -> int:
    """Map phone/email handles -> display names from macOS Contacts (all sources)."""
    base = HOME / "Library" / "Application Support" / "AddressBook" / "Sources"
    if not base.exists():
        return 0
    n = 0
    for src in base.glob("*/AddressBook-v22.abcddb"):
        tmp = _copy_locked_db(src)
        if not tmp:
            continue
        try:
            ac = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
            for num, fn, ln, org in ac.execute(
                "SELECT p.ZFULLNUMBER, r.ZFIRSTNAME, r.ZLASTNAME, r.ZORGANIZATION "
                "FROM ZABCDPHONENUMBER p JOIN ZABCDRECORD r ON p.ZOWNER = r.Z_PK "
                "WHERE p.ZFULLNUMBER IS NOT NULL").fetchall():
                key = cs.norm_phone(num)
                name = (" ".join(x for x in (fn, ln) if x) or (org or "")).strip()
                if key and name:
                    cs.upsert_contact(conn, key, "phone", name)
                    n += 1
            for ad, fn, ln, org in ac.execute(
                "SELECT e.ZADDRESS, r.ZFIRSTNAME, r.ZLASTNAME, r.ZORGANIZATION "
                "FROM ZABCDEMAILADDRESS e JOIN ZABCDRECORD r ON e.ZOWNER = r.Z_PK "
                "WHERE e.ZADDRESS IS NOT NULL").fetchall():
                key = (ad or "").strip().lower()
                name = (" ".join(x for x in (fn, ln) if x) or (org or "")).strip()
                if key and name:
                    cs.upsert_contact(conn, key, "email", name)
                    n += 1
            ac.close()
        except sqlite3.Error:
            pass
        finally:
            shutil.rmtree(tmp.parent, ignore_errors=True)
    conn.commit()
    return n


def backfill_all(conn: sqlite3.Connection) -> dict:
    """Run every comms source once (contacts first so names exist when cadence upserts)."""
    return {"contacts": resolve_contacts(conn),
            "imessage": ingest_imessage_meta(conn),
            "email": ingest_mail_meta(conn)}
