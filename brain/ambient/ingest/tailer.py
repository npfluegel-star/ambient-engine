"""Spool tailer: NDJSON spool files -> events table.

Tails daily-rotated `events-YYYYMMDD.ndjson` files from a persisted cursor,
handling rotation (advancing to the next day's file once the current one is
fully consumed). Only whole lines (terminated by '\\n') are processed; a partial
trailing line is left until its newline arrives. Inserts are idempotent.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from ambient import spoolcrypto
from ambient.config import Paths, Settings, paths
from ambient.ingest.normalize import NormalizeError, normalize
from ambient.enrich import eventkit
from ambient.ingest.offset import Offset
from ambient.ingest.redact import redact_event
from ambient.store import events


class SpoolTailer:
    def __init__(self, p: Paths | None = None):
        self.paths = p or paths()
        self.offset = Offset.load(self.paths.offset_path)

    def _spool_files(self) -> list[str]:
        """Spool filenames sorted ascending (date order == lexical order)."""
        d = self.paths.spool_dir
        if not d.exists():
            return []
        return sorted(f.name for f in d.iterdir()
                      if f.name.startswith("events-") and f.name.endswith(".ndjson"))

    def _secure_delete(self, path: Path) -> None:
        spoolcrypto.secure_delete(path)

    def _process_file(self, conn: sqlite3.Connection, name: str, start: int,
                      redact: bool = True, pii: bool = True,
                      key: bytes | None = None) -> tuple[int, int]:
        """Process whole lines in `name` from byte `start`.

        Returns (new_byte_pos, inserted_count). new_byte_pos advances only past
        complete (newline-terminated) lines.
        """
        path: Path = self.paths.spool_dir / name
        inserted = 0
        pos = start
        with path.open("rb") as fh:
            fh.seek(start)
            for raw in fh:
                if not raw.endswith(b"\n"):
                    break  # partial trailing line; wait for the rest
                pos += len(raw)
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                # Plaintext lines start with '{'; everything else is encrypted.
                if line[0] == "{":
                    payload = line
                else:
                    payload = spoolcrypto.decrypt_line(line, key) if key else None
                    if payload is None:
                        continue  # no key / corrupt — skip, advance past it
                try:
                    obj = json.loads(payload)
                except json.JSONDecodeError:
                    continue  # skip garbage, but still advance past it
                # Calendar events (from the EventKit watcher) go to enrichments,
                # not the events table — route before normalize's type allowlist.
                if isinstance(obj, dict) and obj.get("type") == "calendar_event":
                    if eventkit.ingest(conn, obj):
                        inserted += 1
                    continue
                try:
                    ev = normalize(obj)
                except NormalizeError:
                    continue  # skip garbage, but still advance past it
                if redact:
                    redact_event(ev, pii=pii)
                if events.insert_event(conn, ev):
                    inserted += 1
        return pos, inserted

    def process_available(self, conn: sqlite3.Connection) -> int:
        """Consume all currently-available whole lines. Returns inserted count."""
        files = self._spool_files()
        if not files:
            return 0

        settings = Settings.load(self.paths)
        redact, pii = settings.redaction, settings.redact_pii
        key = spoolcrypto.load_key(self.paths)

        # Resume point: saved file if it still exists, else the earliest file.
        if self.offset.file not in files:
            self.offset = Offset(file=files[0], pos=0)

        total = 0
        idx = files.index(self.offset.file)
        for name in files[idx:]:
            start = self.offset.pos if name == self.offset.file else 0
            pos, inserted = self._process_file(conn, name, start, redact=redact,
                                               pii=pii, key=key)
            total += inserted
            self.offset = Offset(file=name, pos=pos)
            self.offset.save(self.paths.offset_path)

            # Advance to a newer file only once this one is fully consumed.
            is_last = name == files[-1]
            fully_read = pos >= (self.paths.spool_dir / name).stat().st_size
            if is_last or not fully_read:
                break
            # Old, fully-consumed rotated file → secure-wipe it.
            self._secure_delete(self.paths.spool_dir / name)
        return total

    def run(self, conn: sqlite3.Connection, interval: float = 1.0,
            stop: threading.Event | None = None) -> None:
        """Poll the spool until `stop` is set (or forever)."""
        stop = stop or threading.Event()
        while not stop.is_set():
            self.process_available(conn)
            stop.wait(interval)
