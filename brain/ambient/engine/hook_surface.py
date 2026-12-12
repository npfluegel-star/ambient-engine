"""What actually fires on every prompt and every tool call — and what it costs.

WHY THIS EXISTS: on 2026-07-29 a plugin's hook surface had to be measured by hand three separate times
in one day. Each time the answer was surprising:

  * five Ambient hooks were injecting ~800 tokens of competing directives on every prompt, blind to each
    other, and nothing reported the total
  * a `violations-surface` hook had fired ~619 times telling the user to run a command that did not exist
  * `ecc@ecc` installed itself and registered 21 `node -e` hooks — 4 firing on every Bash call, 5 on
    every Edit, ~70 ms each, which is ~2,200 process spawns and ~155 s of wall time in one session

None of that was visible anywhere. A `/plugin install` is one command and its hook surface is invisible
afterwards, which is how a stack accumulates a tax nobody chose. This module makes it a report.

Read-only: it enumerates configuration and can OPTIONALLY time a hook by running it with an empty
payload. It never edits a settings file — deciding what to disable is a human act.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

HOME = Path.home()

#: Every place Claude Code reads hooks from. Order is informational only — hooks on one event all fire
#: in PARALLEL and their order is not guaranteed, which is exactly why five of them could compete
#: without anyone noticing.
def _settings_files() -> list[tuple[str, Path]]:
    out = [("user settings", HOME / ".claude" / "settings.json"),
           ("user settings.local", HOME / ".claude" / "settings.local.json"),
           ("managed", Path("/Library/Application Support/ClaudeCode/managed-settings.json"))]
    return [(label, p) for label, p in out if p.is_file()]


def _plugin_manifests() -> list[tuple[str, Path]]:
    """Installed plugin hook manifests. Only `<plugin>/hooks/hooks.json` is conventionally loaded —
    nested ones (e.g. `hooks/memory-persistence/hooks.json`) and `.cursor/` copies are scaffolds, and
    counting them would overstate the surface."""
    cache = HOME / ".claude" / "plugins" / "cache"
    if not cache.is_dir():
        return []
    # Only ONE version of a plugin is loaded, but `cache` keeps every version ever installed — vercel
    # had 0.44.0 and 0.45.1 side by side, superpowers 6.1.1 and 6.2.0. Counting both DOUBLES those
    # plugins' apparent hook surface, which is the same dedup bug the tool catalog had. Newest mtime wins.
    best: dict[tuple[str, str], tuple[float, str, Path]] = {}
    for p in cache.glob("*/*/*/hooks/hooks.json"):
        if ".cursor" in p.parts:
            continue
        market, plugin, version = p.relative_to(cache).parts[:3]
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        key = (market, plugin)
        if key in best and best[key][0] >= mtime:
            continue
        best[key] = (mtime, f"plugin {plugin}@{market} {version}", p)
    return [(label, path) for _, label, path in best.values()]


def _enabled_plugins() -> dict[str, bool]:
    try:
        d = json.loads((HOME / ".claude" / "settings.json").read_text(errors="replace"))
        return dict(d.get("enabledPlugins") or {})
    except (OSError, ValueError):
        return {}


def _walk(obj: Any, source: str) -> list[dict[str, Any]]:
    """Pull (event, matcher, command) out of a settings/manifest `hooks` object."""
    rows: list[dict[str, Any]] = []
    hooks = (obj or {}).get("hooks") or {}
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            continue
        for g in groups:
            if not isinstance(g, dict):
                continue
            matcher = g.get("matcher") or "*"
            for h in (g.get("hooks") or []):
                if not isinstance(h, dict):
                    continue
                rows.append({"event": event, "matcher": matcher,
                             "command": (h.get("command") or "").strip(),
                             "timeout": h.get("timeout"), "source": source})
    return rows


def collect() -> list[dict[str, Any]]:
    """Every registered hook, from every source Claude Code reads."""
    rows: list[dict[str, Any]] = []
    for label, path in _settings_files():
        try:
            rows += _walk(json.loads(path.read_text(errors="replace")), label)
        except (OSError, ValueError):
            continue
    enabled = _enabled_plugins()
    for label, path in _plugin_manifests():
        m = re.match(r"plugin (\S+) ", label)
        key = m.group(1) if m else ""
        # A disabled plugin's manifest is on disk but not loaded. Counting it would overstate the tax.
        if key and key in enabled and not enabled[key]:
            continue
        try:
            rows += _walk(json.loads(path.read_text(errors="replace")), label)
        except (OSError, ValueError):
            continue
    return rows


#: What a matcher expands to for the purpose of "how many fire on ONE Bash call". `*` matches every
#: tool; a pipe-separated list matches its members.
def _matches(matcher: str, tool: str) -> bool:
    m = (matcher or "*").strip()
    if m in ("", "*"):
        return True
    return tool in [x.strip() for x in m.split("|")]


def per_tool_call(rows: list[dict[str, Any]], tool: str = "Bash") -> list[dict[str, Any]]:
    """The hooks that fire on ONE call to `tool` — the number that actually costs latency.

    This is the question nobody could answer by reading a settings file: four `ecc` matchers
    (`Bash`, `*`, `*`, `Bash|Write|Edit|MultiEdit`) all fire on a plain Bash call, and you only see
    that by expanding them.
    """
    return [r for r in rows
            if r["event"] in ("PreToolUse", "PostToolUse") and _matches(r["matcher"], tool)]


def _kind(command: str) -> str:
    c = command.strip()
    if c.startswith("if ") or ";" in c.split()[0:1]:
        return "shell-guard"
    first = (c.split() or [""])[0]
    if "node" in first:
        return "node"
    if "python" in first:
        return "python"
    if first.endswith(".sh") or "bash" in first or "sh" == first:
        return "shell"
    return Path(first).name or "?"


def time_hook(command: str, timeout: float = 8.0) -> float | None:
    """Wall-clock ms for one invocation with an EMPTY JSON payload.

    Optional and off by default: it RUNS the hook. A hook that is fail-open and side-effect-free on an
    empty payload is safe to time; one that is not, is not. Never used on anything matching
    `_UNSAFE_TO_TIME`.
    """
    try:
        t0 = time.perf_counter()
        subprocess.run(command, shell=True, input="{}", capture_output=True,
                       text=True, timeout=timeout)
        return (time.perf_counter() - t0) * 1000
    except Exception:      # noqa: BLE001 — a hook that won't run is a datum, not an error
        return None


#: Never time these: they mutate state, hit a network, or are known to be expensive. Timing is a
#: convenience, and a convenience must not have side effects.
_UNSAFE_TO_TIME = re.compile(r"\b(keel verify|git (commit|push)|npm |uv run ambient (wipe|retrain)"
                             r"|launchctl|rm |curl |install)", re.I)


def report(measure: bool = False, tool: str = "Bash") -> dict[str, Any]:
    """The whole picture: hooks by event, what fires per tool call, and optionally what it costs."""
    rows = collect()
    by_event: dict[str, int] = {}
    by_source: dict[str, int] = {}
    for r in rows:
        by_event[r["event"]] = by_event.get(r["event"], 0) + 1
        by_source[r["source"]] = by_source.get(r["source"], 0) + 1

    fires = per_tool_call(rows, tool)
    prompt_hooks = [r for r in rows if r["event"] == "UserPromptSubmit"]

    measured: list[dict[str, Any]] = []
    total_ms = 0.0
    if measure:
        for r in fires + prompt_hooks:
            if _UNSAFE_TO_TIME.search(r["command"]):
                measured.append({**r, "ms": None, "skipped": "unsafe to run"})
                continue
            ms = time_hook(r["command"])
            if ms is not None:
                total_ms += ms
            measured.append({**r, "ms": ms, "kind": _kind(r["command"])})

    return {
        "total": len(rows),
        "by_event": dict(sorted(by_event.items(), key=lambda kv: -kv[1])),
        "by_source": dict(sorted(by_source.items(), key=lambda kv: -kv[1])),
        "fires_per_tool_call": len(fires),
        "tool": tool,
        "on_user_prompt": len(prompt_hooks),
        "rows": rows,
        "measured": measured,
        "measured_total_ms": round(total_ms, 1) if measure else None,
    }


# ------------------------------------------------------------------ change detection
#
# `ambient hook-surface` is a diagnostic, and a diagnostic with no caller is the orphan pattern this
# stack keeps producing (propose_bolder, bin/flower-merge, the scoreboard writer — all built, correct,
# invoked by nothing). But a full report every session would be wallpaper, and wallpaper is the OTHER
# failure mode (a hook fired 619 times about a nonexistent command precisely because nobody read it).
#
# The resolution is to surface the CHANGE, not the state. A plugin quietly registering 21 hooks is worth
# exactly one line; an unchanged surface is worth none. `ecc@ecc` would have been caught on the day it
# installed instead of ten days later by hand.

_META_KEY = "hook_surface_fingerprint"


def fingerprint(rows: list[dict[str, Any]] | None = None) -> str:
    """Hash of the SHAPE — (event, matcher, source, command) per hook. Changes when a hook is added,
    removed, re-matched or re-pointed; stable across a plugin version bump that keeps the same hooks."""
    import hashlib
    rows = collect() if rows is None else rows
    key = "\n".join(sorted(f'{r["event"]}|{r["matcher"]}|{r["source"]}|{r["command"]}' for r in rows))
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def snapshot(rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    rows = collect() if rows is None else rows
    per_source: dict[str, int] = {}
    for r in rows:
        per_source[r["source"]] = per_source.get(r["source"], 0) + 1
    return {"fp": fingerprint(rows), "total": len(rows), "per_source": per_source}


def diff_since_last(conn, *, record: bool = True) -> dict[str, Any] | None:
    """Compare the live surface against the last recorded one. Returns None when unchanged (or on the
    very first run, which establishes the baseline rather than reporting a spurious change).

    `record=False` makes it a pure read — used by tests and by anything that must not mutate.
    """
    now = snapshot()
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (_META_KEY,)).fetchone()
        prev = json.loads(row[0]) if row and row[0] else None
    except Exception:      # noqa: BLE001 — a missing meta table is a first run, not an error
        prev = None

    if record:
        try:
            conn.execute("INSERT INTO meta (key, value) VALUES (?,?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (_META_KEY, json.dumps(now)))
            conn.commit()
        except Exception:      # noqa: BLE001 — recording is best-effort; never break a brief over it
            pass

    if prev is None or prev.get("fp") == now["fp"]:
        return None

    added, removed = [], []
    old_src = prev.get("per_source") or {}
    for src in set(old_src) | set(now["per_source"]):
        d = now["per_source"].get(src, 0) - old_src.get(src, 0)
        if d > 0:
            added.append((src, d))
        elif d < 0:
            removed.append((src, -d))
    return {"before": prev.get("total"), "after": now["total"],
            "added": sorted(added, key=lambda x: -x[1]), "removed": sorted(removed, key=lambda x: -x[1])}
