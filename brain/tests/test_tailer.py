import json

import pytest

from ambient.config import Paths
from ambient.ingest.tailer import SpoolTailer
from ambient.store import db, events


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    p = Paths(tmp_path).ensure()
    db.init(p)
    conn = db.connect(p)
    yield p, conn
    conn.close()


def _line(i: int, day: str = "20260624") -> str:
    return json.dumps({
        "id": f"0190a1b2-c3d4-7e5f-8a9b-0000000000{i:02d}",
        "ts": f"2026-{day[4:6]}-{day[6:8]}T10:{i:02d}:00-07:00",
        "type": "focus_switch",
        "app": "com.x",
        "app_name": f"App{i}",
        "window_title": f"Window {i}",
        "dwell_seconds": i,
        "is_idle": False,
    })


def _write(p: Paths, day: str, lines, newline_last=True):
    path = p.spool_dir / f"events-{day}.ndjson"
    text = "".join(l + "\n" for l in lines)
    if not newline_last and text.endswith("\n"):
        text = text[:-1]
    with path.open("a", encoding="utf-8") as fh:
        fh.write(text)
    return path


def test_basic_ingest(env):
    p, conn = env
    _write(p, "20260624", [_line(1), _line(2), _line(3)])
    assert SpoolTailer(p).process_available(conn) == 3
    assert events.count(conn) == 3


def test_exactly_once_across_restart(env):
    p, conn = env
    _write(p, "20260624", [_line(1), _line(2)])
    t1 = SpoolTailer(p)
    assert t1.process_available(conn) == 2

    # New tailer reloads the persisted offset; appended lines only.
    _write(p, "20260624", [_line(3), _line(4)])
    t2 = SpoolTailer(p)
    assert t2.process_available(conn) == 2
    assert events.count(conn) == 4

    # Nothing new -> no inserts.
    assert t2.process_available(conn) == 0


def test_partial_trailing_line_waits(env):
    p, conn = env
    _write(p, "20260624", [_line(1)])
    _write(p, "20260624", [_line(2)], newline_last=False)  # no trailing newline
    t = SpoolTailer(p)
    assert t.process_available(conn) == 1  # only the complete line
    # Complete the partial line.
    with (p.spool_dir / "events-20260624.ndjson").open("a") as fh:
        fh.write("\n")
    assert t.process_available(conn) == 1
    assert events.count(conn) == 2


def test_rotation_advances(env):
    p, conn = env
    _write(p, "20260624", [_line(1), _line(2)])
    t = SpoolTailer(p)
    assert t.process_available(conn) == 2
    # Next day's file appears.
    _write(p, "20260625", [_line(3, "20260625"), _line(4, "20260625")])
    assert t.process_available(conn) == 2
    assert events.count(conn) == 4


def test_dedup_when_offset_lost(env):
    p, conn = env
    _write(p, "20260624", [_line(1), _line(2)])
    assert SpoolTailer(p).process_available(conn) == 2
    # Simulate a lost cursor: a brand-new tailer with offset file removed.
    p.offset_path.unlink(missing_ok=True)
    fresh = SpoolTailer(p)
    assert fresh.process_available(conn) == 0  # ids already present -> no dupes
    assert events.count(conn) == 2
