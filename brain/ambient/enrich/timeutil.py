"""Normalise provider datetimes to UTC ISO-8601 'Z' (matching event ts)."""

from __future__ import annotations

import re
from datetime import datetime, timezone


def to_utc_z(value: str | None) -> str | None:
    if not value:
        return None
    v = value.strip()
    # All-day date (YYYY-MM-DD) -> midnight UTC.
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return f"{v}T00:00:00Z"
    # Trim sub-second precision beyond microseconds (Graph emits 7 digits).
    m = re.match(r"^(.*T\d{2}:\d{2}:\d{2})\.(\d+)(.*)$", v)
    if m:
        v = f"{m.group(1)}.{m.group(2)[:6]}{m.group(3)}"
    try:
        if v.endswith("Z"):
            dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
        else:
            dt = datetime.fromisoformat(v)
            if dt.tzinfo is None:  # Graph returns naive UTC (we ask for UTC)
                dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
