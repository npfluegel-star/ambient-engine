"""The "voice" corpus — real the user reference points from local sources (git commits,
shell, docs, sent iMessages, browser titles). Each ingester is read-only of your own
data, fail-safe (returns 0 on any error), and idempotent (dedup by `ref`). All local +
encrypted; never pushed.
"""

from __future__ import annotations

import email
import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import tempfile
from email import policy
from pathlib import Path

HOME = Path.home()
_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".build",
             "Library", "adapters", "data"}


def _h(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:16]


def _insert(conn: sqlite3.Connection, ref: str, source: str, text: str,
            ts: str | None = None, meta: dict | None = None) -> int:
    t = (text or "").strip()
    if len(t) < 5:
        return 0
    cur = conn.execute(
        "INSERT OR IGNORE INTO voice (ref, source, ts, text, meta) VALUES (?,?,?,?,?)",
        (ref, source, ts, t[:4000], json.dumps(meta or {})))
    return cur.rowcount


def ingest_git(conn: sqlite3.Connection, max_per_repo: int = 400) -> int:
    """Your authored commit messages across repos under ~ (work voice)."""
    roots = set()
    for base in (HOME, HOME / "Desktop", HOME / "tool3", HOME / "Documents"):
        if base.exists():
            roots.update(d for d in base.iterdir() if (d / ".git").is_dir())
    n = 0
    for repo in roots:
        try:
            name = subprocess.run(["git", "-C", str(repo), "config", "user.name"],
                                  capture_output=True, text=True, timeout=5).stdout.strip()
            out = subprocess.run(
                ["git", "-C", str(repo), "log", f"--author={name}" if name else "--all",
                 f"-{max_per_repo}", "--no-merges", "--format=%H%x1f%aI%x1f%s%x1e"],
                capture_output=True, text=True, timeout=20).stdout
        except Exception:  # noqa: BLE001
            continue
        for rec in out.split("\x1e"):
            parts = rec.strip().split("\x1f")
            if len(parts) >= 3:
                n += _insert(conn, f"git:{parts[0]}", "git", parts[2], ts=parts[1],
                             meta={"repo": repo.name})
    return n


def ingest_shell(conn: sqlite3.Connection, path: Path | None = None,
                 limit: int = 4000) -> int:
    """Your shell commands (~/.zsh_history)."""
    p = path or HOME / ".zsh_history"
    if not p.exists():
        return 0
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return 0
    n = 0
    for line in lines[-limit:]:
        cmd = line.split(";", 1)[1] if line.startswith(":") and ";" in line else line
        n += _insert(conn, f"shell:{_h(cmd.strip())}", "shell", cmd.strip())
    return n


def ingest_docs(conn: sqlite3.Connection, dirs: list[Path] | None = None,
                max_chars: int = 4000) -> int:
    """Markdown/text docs you've authored."""
    n = 0
    for base in (dirs or [HOME / "Documents", HOME / "Desktop"]):
        if not base.exists():
            continue
        for f in list(base.rglob("*.md")) + list(base.rglob("*.txt")):
            if _SKIP_DIRS & set(f.parts):
                continue
            try:
                if f.stat().st_size > 200_000:
                    continue
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            n += _insert(conn, f"doc:{f}", "doc", text[:max_chars], meta={"path": str(f)})
    return n


def _copy_locked_db(src: Path) -> Path | None:
    """Copy a (possibly WAL-locked) sqlite db + sidecars to temp for safe reading."""
    try:
        tmp = Path(tempfile.mkdtemp()) / "copy.db"
        shutil.copy2(src, tmp)
        for suf in ("-wal", "-shm"):
            s = Path(str(src) + suf)
            if s.exists():
                shutil.copy2(s, Path(str(tmp) + suf))
        return tmp
    except OSError:
        return None


def ingest_messages(conn: sqlite3.Connection, limit: int = 6000) -> int:
    """Your sent iMessages (chat.db, is_from_me=1). Needs Full Disk Access; fails safe
    (returns 0) without it."""
    src = HOME / "Library" / "Messages" / "chat.db"
    if not src.exists():
        return 0
    tmp = _copy_locked_db(src)
    if not tmp:
        return 0
    try:
        mc = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
        rows = mc.execute(
            "SELECT text FROM message WHERE is_from_me=1 AND text IS NOT NULL "
            "AND length(text) > 4 ORDER BY date DESC LIMIT ?", (limit,)).fetchall()
        mc.close()
    except sqlite3.Error:
        return 0
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)
    return sum(_insert(conn, f"msg:{_h(t)}", "message", t) for (t,) in rows)


def ingest_browser(conn: sqlite3.Connection, limit: int = 5000) -> int:
    """Chrome history page titles (navigation voice)."""
    src = (HOME / "Library" / "Application Support" / "Google" / "Chrome"
           / "Default" / "History")
    if not src.exists():
        return 0
    tmp = _copy_locked_db(src)
    if not tmp:
        return 0
    try:
        bc = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
        rows = bc.execute("SELECT title, url FROM urls WHERE title != '' "
                          "ORDER BY last_visit_time DESC LIMIT ?", (limit,)).fetchall()
        bc.close()
    except sqlite3.Error:
        return 0
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)
    return sum(_insert(conn, f"web:{_h(u)}", "browser", title, meta={"url": u})
               for title, u in rows)


_QUOTE = re.compile(
    r"\n(On .{0,80}wrote:|From: .{0,90}|-{2,}\s*Original Message|Get Outlook for|"
    r"Sent from my )", re.I)


def _email_text(msg) -> str | None:
    """Plain-text body of an email message."""
    try:
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() == "text/plain":
                    return part.get_content()
            return None
        return msg.get_content()
    except (LookupError, ValueError, KeyError):
        return None


def _clean_body(text: str) -> str:
    """Keep just the user's written part — trim quoted history + signatures."""
    t = text.replace("\r\n", "\n").strip()
    m = _QUOTE.search(t)
    if m:
        t = t[:m.start()]
    return "\n".join(ln for ln in t.split("\n") if not ln.startswith(">")).strip()


def ingest_mail(conn: sqlite3.Connection, limit: int = 5000) -> int:
    """Sent mail from Apple Mail's LOCAL store (~/Library/Mail) — ALL accounts,
    including Gmail. Needs Full Disk Access; fails safe (returns 0) without it."""
    root = HOME / "Library" / "Mail"
    if not root.exists():
        return 0
    sent: list[Path] = []
    try:
        for p in root.rglob("*.emlx"):
            if "Sent" in str(p):                    # Sent / Sent Messages mailbox
                sent.append(p)
                if len(sent) >= limit:
                    break
    except OSError:
        return 0
    n = 0
    for p in sent:
        try:
            raw = p.read_bytes()
            nl = raw.find(b"\n")
            count = int(raw[:nl])                    # .emlx: <byte-count>\n<message>\n<plist>
            msg = email.message_from_bytes(raw[nl + 1:nl + 1 + count], policy=policy.default)
            body = _clean_body(_email_text(msg) or "")
        except (OSError, ValueError, IndexError):
            continue
        if body:
            n += _insert(conn, f"mail:{p.name}", "email", body, meta={"mailbox": "sent"})
    return n


def backfill_all(conn: sqlite3.Connection) -> dict:
    """Run every local source once. Returns per-source new-record counts."""
    counts = {
        "git": ingest_git(conn),
        "shell": ingest_shell(conn),
        "doc": ingest_docs(conn),
        "mail": ingest_mail(conn),
        "message": ingest_messages(conn),
        "browser": ingest_browser(conn),
    }
    conn.commit()
    return counts
