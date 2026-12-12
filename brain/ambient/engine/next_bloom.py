"""The Flower F2 — AMBIENT FALLBACK bloom cadence (corrected re-bloom).

The user's live decider [SUPERSEDED 2026-07-29: `deploy/bloom-hook.py` was registered in no settings file and has
now been DELETED; `deploy/route-hook.py` absorbed the bloom directive] was the in-SESSION hook: the running Claude Code session reads the
full thread and calls the bloom size itself, for free. `engine.flower_trigger.should_bloom` (model-grade,
Ollama) exists for the one case the live decider can't cover — stretches with NO live session watching (the
brain running unattended). This module wires that AMBIENT fallback onto its own daemon cadence.

A prior flower run wired this the wrong way and was refuted. The corrections baked into this version:
  - Lives ENTIRELY here + the `next_bloom` cadence block in `__main__.py` — NOT in judgment/extract.py, which
    has no daemon caller and mixes this decision into unrelated qwen episode-mining upkeep.
  - Never walks historical decision points. Each pass looks only at session transcript files that have
    CHANGED since the last look (the same staleness check `enrich.claude_code.ingest()` uses — comparing
    `code_sessions.source_mtime` against the file's mtime), and inside each fresh file it sizes only the
    LATEST decision point (the most recent real user prompt) — never a backlog of past turns.
  - On bud/full it PROPOSES a `goal_inbox` candidate (source='ambient_fallback') for the user to approve — never a
    `petal_pool` deposit, never a dispatch. Approval stays authority-token-gated; this module can only suggest.

Defensive by design (ROBUST stance): a malformed/empty transcript, a missing prior_action/situation, Ollama
being down (should_bloom's own fail-open to 'none'), a goal_inbox write failure, and a large backlog of dirty
sessions are all handled without raising past `run_pass` — one bad session can never sink the pass, and the
pass can never sink the daemon tick. A hard per-tick BUDGET CAP bounds how many `should_bloom` calls (each a
real model round-trip) a single tick can issue, so a big backlog of freshly-touched sessions can't hammer
Ollama or block the loop. Idempotency: the dedup key is session_id + a hash of the exact prompt text, so the
SAME (session, prompt) pair proposes at most once — including across ticks, since `goal_inbox.propose` is a
no-op refresh for an already-pending ref and a no-op entirely for an already-decided one.
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Any

from ambient.enrich import claude_code as cc

DEFAULT_BUDGET = 4  # mirrors sessions_engine.label_sessions' default per-tick LLM budget


def _dirty_sessions(conn: sqlite3.Connection, limit: int) -> list[Path]:
    """Transcript files that changed since `code_sessions.source_mtime` last recorded them — the SAME
    staleness comparison `claude_code.ingest()` uses, reused here (not reimplemented) so 'fresh' means exactly
    what the rest of the brain already means by it. Newest-changed first, capped at `limit` so a huge backlog
    can never make this walk the whole projects directory looking for work. Fails open to an empty list on any
    filesystem/DB error — a broken scan must never crash the cadence."""
    try:
        if not cc.PROJECTS.exists():
            return []
        existing = {r["session_id"]: (r["source_mtime"] or 0.0)
                    for r in conn.execute("SELECT session_id, source_mtime FROM code_sessions")}
        files = sorted(cc.PROJECTS.glob("**/*.jsonl"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except Exception:  # noqa: BLE001 — a filesystem/DB hiccup must not crash the cadence
        return []
    dirty: list[Path] = []
    for f in files:
        try:
            mtime = f.stat().st_mtime
        except OSError:
            continue
        sid = f.stem
        if sid in existing and mtime <= existing[sid] + 0.5:
            continue  # unchanged since claude_code last looked at it — not a fresh tail
        dirty.append(f)
        if len(dirty) >= max(0, limit):
            break
    return dirty


def _latest_decision_point(path: Path) -> dict[str, str] | None:
    """Parse ONE session file with claude_code's own parser (no separate history walk) and surface only its
    LATEST decision point: {session_id, ask, prior_action, situation}. Returns None for anything that isn't a
    usable decision point — a malformed file, one with no real user prompt yet, or a blank latest prompt — so
    the caller can just skip it. Never raises: any parse failure is swallowed here so it can't propagate."""
    try:
        rec = cc._parse(path)
    except Exception:  # noqa: BLE001 — a malformed/unreadable transcript must never break the cadence
        return None
    if not isinstance(rec, dict):
        return None
    prompts = rec.get("prompts") or []
    if not prompts:
        return None
    last = prompts[-1]
    if not isinstance(last, dict):
        return None
    ask = str(last.get("text") or "").strip()
    if not ask:
        return None
    prev = prompts[-2] if len(prompts) > 1 and isinstance(prompts[-2], dict) else None
    if prev is not None:
        prior_action = (f"{int(prev.get('edits_after') or 0)} edit(s), "
                        f"{int(prev.get('commands_after') or 0)} command(s) since")
        situation = str(prev.get("text") or "").strip()
    else:
        prior_action = "session start"
        situation = ""
    return {"session_id": path.stem, "ask": ask, "prior_action": prior_action, "situation": situation}


def _dedup_ref(session_id: str, ask: str) -> str:
    """Idempotency key: session + a content hash of the exact prompt text. The same (session, prompt) pair can
    never double-propose, including across ticks — goal_inbox.propose() is a dedup no-op (refresh if still
    pending, silent skip if already decided) once this ref exists."""
    h = hashlib.sha1((ask or "").encode("utf-8", "replace")).hexdigest()[:16]
    return f"{session_id}:{h}"


def run_pass(conn: sqlite3.Connection, budget: int = DEFAULT_BUDGET) -> dict[str, Any]:
    """One cadence tick. Sizes the LATEST decision point of up to `budget` freshly-changed sessions via
    engine.flower_trigger.should_bloom and PROPOSES (never dispatches) a goal_inbox candidate for each
    bud/full — deposit-only. Returns {"scanned", "proposed"}. Fail-open at every layer:
      - a dirty-file scan failure -> empty scan, proposed=0
      - a malformed/empty session -> skipped, doesn't sink the pass
      - should_bloom raising (Ollama down, whatever) -> treated as 'none' for that session, skipped
      - a goal_inbox write failure -> that session's proposal is dropped, the pass continues

    The per-tick BUDGET CAP is enforced twice (the scan itself is capped at `budget`, and the loop below is
    ALSO capped at `budget`) so a bug in the scan can never let more than `budget` real should_bloom calls fire
    in one tick — defense in depth against hammering Ollama on a large backlog."""
    budget = max(0, int(budget or 0))
    out = {"scanned": 0, "proposed": 0}
    if budget == 0:
        return out
    try:
        files = _dirty_sessions(conn, budget)
    except Exception:  # noqa: BLE001 — belt-and-suspenders; _dirty_sessions already fails open internally
        return out
    from ambient.engine import flower_trigger
    from ambient.store import goal_inbox

    for f in files[:budget]:
        out["scanned"] += 1
        try:
            dp = _latest_decision_point(f)
            if dp is None:
                continue
            try:
                r = flower_trigger.should_bloom(dp["ask"], prior_action=dp["prior_action"],
                                                situation=dp["situation"])
            except Exception:  # noqa: BLE001 — should_bloom already fails open internally; belt-and-suspenders
                continue
            size = r.get("size") if isinstance(r, dict) else None
            if size not in (flower_trigger.BUD, flower_trigger.FULL):
                continue
            title = f"Ambient fallback bloom ({size}): {dp['ask'][:80]}"
            why = (r.get("why") if isinstance(r, dict) else None) or ""
            detail = f"why: {why} | session {dp['session_id']}"
            ref = _dedup_ref(dp["session_id"], dp["ask"])
            score = 1.0 if size == flower_trigger.FULL else 0.5
            gid = goal_inbox.propose(conn, "ambient_fallback", ref, title, detail, score=score)
            if gid is not None:
                out["proposed"] += 1
        except Exception:  # noqa: BLE001 — one bad session (incl. a goal_inbox write failure) must never sink the pass
            continue
    return out
