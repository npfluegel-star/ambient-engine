"""Persisted ingest cursor: which spool file + byte offset we've consumed.

Correctness does NOT depend on this being exact — `insert_event` dedups on the
agent's event id, so re-reading lines after a crash is harmless. The offset is
a performance optimisation that lets the tailer resume without rescanning.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class Offset:
    file: str = ""   # spool filename, e.g. "events-20260624.ndjson"
    pos: int = 0     # byte position within that file

    @classmethod
    def load(cls, path: Path) -> "Offset":
        try:
            data = json.loads(path.read_text())
            return cls(file=data.get("file", ""), pos=int(data.get("pos", 0)))
        except (FileNotFoundError, json.JSONDecodeError, ValueError):
            return cls()

    def save(self, path: Path) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self)))
        tmp.replace(path)  # atomic
