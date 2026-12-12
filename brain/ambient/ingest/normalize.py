"""Raw spool record -> canonical event dict.

The Swift agent writes one JSON object per line. This validates and coerces a
raw record into the shape `events.insert_event` expects. Unknown/garbage lines
raise NormalizeError so the tailer can skip and log them.
"""

from __future__ import annotations

from typing import Any

EVENT_TYPES = {
    "focus_switch", "dwell_tick", "idle", "sleep", "wake",
    "keystroke", "screen_ocr",  # v2 text-bearing capture
    "active_tick",              # content-free engaged-time heartbeat
}


class NormalizeError(ValueError):
    """A spool line could not be turned into a valid event."""


def _str_or_none(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def normalize(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise NormalizeError("record is not an object")

    ev_id = _str_or_none(raw.get("id"))
    ts = _str_or_none(raw.get("ts"))
    ev_type = _str_or_none(raw.get("type"))

    if not ev_id:
        raise NormalizeError("missing id")
    if not ts:
        raise NormalizeError("missing ts")
    if ev_type not in EVENT_TYPES:
        raise NormalizeError(f"bad type: {ev_type!r}")

    try:
        dwell = int(raw.get("dwell_seconds") or 0)
    except (TypeError, ValueError):
        dwell = 0

    return {
        "id": ev_id,
        "ts": ts,
        "type": ev_type,
        "app": _str_or_none(raw.get("app")),
        "app_name": _str_or_none(raw.get("app_name")),
        "window_title": _str_or_none(raw.get("window_title")),
        "dwell_seconds": dwell,
        "prev_app": _str_or_none(raw.get("prev_app")),
        "is_idle": 1 if raw.get("is_idle") else 0,
        "source": _str_or_none(raw.get("source")) or "agent",
        "schema_v": int(raw.get("schema_v") or 1),
        # v2: OCR'd screen text or buffered keystrokes for this segment.
        "text": _str_or_none(raw.get("text")),
    }


def fts_text(ev: dict[str, Any]) -> str:
    """Human-readable text indexed for keyword search."""
    parts = [ev.get("app_name"), ev.get("window_title"), ev.get("text")]
    return " ".join(p for p in parts if p)
