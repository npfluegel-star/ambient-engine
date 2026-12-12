"""Entity store: companies / people / docs, with aliases for matching.

Resolution is alias-substring based: an entity matches a piece of text if any of
its aliases appears as a case-insensitive, word-boundary substring. Longer
aliases win (more specific). Aliases are seeded from a user config and from
calendar data (M3); the LLM can propose new ones (M4, optional).
"""

from __future__ import annotations

import re
import sqlite3

# Names that resolve as "entities" but are really apps / domains / self — noise
# when surfaced as your meaningful work entities. Filtered at the surfacing layer
# (top entities, behavior patterns), not deleted.
GENERIC_ENTITIES = {
    "claude", "google", "microsoft", "apple", "linkedin", "youtube",
    "the athletic", "twitter", "x", "chrome", "google chrome", "safari",
    "finder", "preview", "messages", "terminal", "granola", "gmail", "outlook",
    "slack", "notion", "example-user", "system settings", "script editor",
    # apps / MCP tools / system processes that fired false-positive entity catches the user dismissed
    # (his verbatim reasons: "Spotify is the music app", "loginwindow is the macOS lock screen",
    # "Box is an MCP tool not a portfolio company", "Airtable is an MCP tool"). Extend as new ones surface —
    # a denylist is the right tool for a finite enumerable app-name set (cheap miss, self-correcting).
    "spotify", "loginwindow", "box", "airtable", "zoom", "facetime", "whatsapp",
    "discord", "telegram", "system events", "dock", "windowserver", "controlcenter",
    "example-user", "cursor", "vscode", "visual studio code", "iterm", "iterm2",
}


def is_generic(name: str | None) -> bool:
    return (name or "").strip().lower() in GENERIC_ENTITIES


def get_or_create(conn: sqlite3.Connection, canonical: str,
                  kind: str = "unknown") -> int:
    canonical = canonical.strip()
    row = conn.execute(
        "SELECT id FROM entities WHERE canonical = ?", (canonical,)
    ).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        "INSERT INTO entities (canonical, kind) VALUES (?, ?)", (canonical, kind)
    )
    entity_id = cur.lastrowid
    add_alias(conn, entity_id, canonical)
    return entity_id


def add_alias(conn: sqlite3.Connection, entity_id: int, alias: str) -> None:
    alias = alias.strip()
    if not alias:
        return
    conn.execute(
        "INSERT OR IGNORE INTO entity_aliases (entity_id, alias) VALUES (?, ?)",
        (entity_id, alias),
    )


def all_aliases(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    """(alias, entity_id) pairs, longest alias first for specificity."""
    rows = conn.execute(
        "SELECT alias, entity_id FROM entity_aliases ORDER BY LENGTH(alias) DESC"
    ).fetchall()
    return [(r["alias"], r["entity_id"]) for r in rows]


def canonical_for(conn: sqlite3.Connection, entity_id: int) -> str | None:
    row = conn.execute(
        "SELECT canonical FROM entities WHERE id = ?", (entity_id,)
    ).fetchone()
    return row["canonical"] if row else None


def _alias_matches(alias: str, text: str) -> bool:
    # Word-boundary, case-insensitive containment.
    return re.search(rf"\b{re.escape(alias)}\b", text, re.IGNORECASE) is not None


def find_by_text(conn: sqlite3.Connection, text: str,
                 aliases: list[tuple[str, int]] | None = None) -> int | None:
    """Return the entity_id whose (longest) alias matches `text`, else None."""
    if not text:
        return None
    pairs = aliases if aliases is not None else all_aliases(conn)
    for alias, entity_id in pairs:  # already longest-first
        if _alias_matches(alias, text):
            return entity_id
    return None


# ---------------------------------------------------------------------------
# Entity KIND — the gate the old system never used.
#
# The resolver stamps every entity 'unknown' and never revisits it, so triggers
# fired on apps, one-off window titles, and system junk indiscriminately (a root
# cause of the 90% noise). We classify kind from *evidence*:
#   - generic : an app/domain/self name on the GENERIC_ENTITIES denylist.
#   - deal    : externally corroborated — appears in your calendar (title,
#               attendees, or a linked event). A real thing you meet about.
#   - project : recurring engagement across ≥PROJECT_MIN_DAYS distinct days.
#   - unknown : a one-off title we can't vouch for → treated as noise, gated out.
# WORK_KINDS are the only ones proactive deal/relationship triggers fire on.
# ---------------------------------------------------------------------------
WORK_KINDS = frozenset({"company", "person", "deal", "project"})
NOISE_KINDS = frozenset({"generic", "app", "system", "unknown"})
PROJECT_MIN_DAYS = 3   # distinct engaged days before an un-corroborated entity counts


def infer_kind(conn: sqlite3.Connection, entity_id: int,
               name: str | None = None) -> str:
    """Best-effort kind from evidence (used when the stored kind is 'unknown')."""
    if name is None:
        name = canonical_for(conn, entity_id)
    if is_generic(name):
        return "generic"
    if not name:
        return "unknown"
    corroborated = conn.execute(
        "SELECT 1 FROM enrichments WHERE kind='calendar_event' "
        "AND (entity_id = ? OR title LIKE ? OR attendees LIKE ?) LIMIT 1",
        (entity_id, f"%{name}%", f"%{name}%"),
    ).fetchone()
    if corroborated:
        return "deal"
    days = conn.execute(
        "SELECT COUNT(DISTINCT substr(ts, 1, 10)) FROM events WHERE entity_id = ?",
        (entity_id,),
    ).fetchone()[0]
    if days >= PROJECT_MIN_DAYS:
        return "project"
    return "unknown"


def kind_of(conn: sqlite3.Connection, entity_id: int,
            name: str | None = None) -> str:
    """The entity's kind: a real stored classification if present, else inferred.
    Generic app/domain/self names always resolve to 'generic' regardless of store."""
    row = conn.execute(
        "SELECT canonical, kind FROM entities WHERE id = ?", (entity_id,)
    ).fetchone()
    if row is None:
        return "unknown"
    nm = name or row["canonical"]
    if is_generic(nm):
        return "generic"
    if row["kind"] and row["kind"] != "unknown":
        return row["kind"]
    return infer_kind(conn, entity_id, nm)


def is_work_entity(conn: sqlite3.Connection, entity_id: int,
                   name: str | None = None) -> bool:
    """True only for real deal/person/company/project entities — the gate that
    keeps proactive triggers off apps, system processes, and one-off titles."""
    return kind_of(conn, entity_id, name) in WORK_KINDS


def backfill_kinds(conn: sqlite3.Connection, limit: int = 500) -> int:
    """Populate entities.kind for rows still stamped 'unknown', turning the
    never-written kind column into a durable gate. Returns rows updated."""
    rows = conn.execute(
        "SELECT id, canonical FROM entities WHERE kind = 'unknown' LIMIT ?",
        (limit,),
    ).fetchall()
    n = 0
    for r in rows:
        k = infer_kind(conn, r["id"], r["canonical"])
        if k != "unknown":
            conn.execute("UPDATE entities SET kind = ? WHERE id = ?", (k, r["id"]))
            n += 1
    return n
