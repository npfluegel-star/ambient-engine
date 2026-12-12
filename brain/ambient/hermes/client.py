"""Hermes API client — calls Hermes CLI commands to dispatch tasks and send messages.

Thin wrapper around hermes CLI: kanban create, webhook subscribe, send.
Loopback-only, no credentials on disk beyond existing config.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def _run(cmd: list[str], timeout: int = 30) -> dict:
    """Run a hermes CLI command and return {ok, stdout, stderr, returncode}."""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(Path(__file__).resolve().parents[2]),  # hermes needs a cwd
        )
        return {
            "ok": proc.returncode == 0,
            "stdout": proc.stdout.strip(),
            "stderr": proc.stderr.strip(),
            "returncode": proc.returncode,
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "stdout": "", "stderr": "timeout", "returncode": -1}
    except Exception as exc:
        return {"ok": False, "stdout": "", "stderr": str(exc), "returncode": -1}


def kanban_create(
    title: str,
    body: str = "",
    assignee: str = "default",
    workspace: str = "scratch",
    priority: int | None = None,
    idempotency_key: str | None = None,
    skill: str | None = None,
    goal: bool = False,
    max_retries: int = 2,
    initial_status: str | None = None,
    max_runtime: str | None = None,
) -> dict:
    """Create a kanban task. Returns {ok, task_id, error}.

    `initial_status` ("blocked" | "running") and `max_runtime` (e.g. "5m") let
    the caller land a task PARKED for review and time-boxed — the isolation the
    locked-down ambient-worker profile is built for.
    """
    # Build all flags FIRST, then terminate option parsing with a bare "--" and
    # pass `title` as the sole trailing positional. Without the "--" separator a
    # title that begins with "--" (e.g. a crafted meeting subject like
    # "--assignee=evil") would be parsed by argparse as a FLAG and could shadow
    # the real --assignee/--body we set here — an argument-injection hole.
    cmd = ["hermes", "kanban", "create", "--body", body, "--assignee", assignee]
    if workspace:
        cmd += ["--workspace", workspace]
    if priority is not None:
        cmd += ["--priority", str(priority)]
    if idempotency_key:
        cmd += ["--idempotency-key", idempotency_key]
    if skill:
        cmd += ["--skill", skill]
    if goal:
        cmd += ["--goal"]
    if initial_status:
        cmd += ["--initial-status", initial_status]
    if max_runtime:
        cmd += ["--max-runtime", max_runtime]
    cmd += ["--max-retries", str(max_retries), "--json"]
    cmd += ["--", title]  # "--" ends option parsing; title can't be read as a flag

    result = _run(cmd)
    if not result["ok"]:
        return {"ok": False, "task_id": None, "error": result["stderr"]}

    try:
        data = json.loads(result["stdout"])
        return {"ok": True, "task_id": data.get("id"), "error": None}
    except (json.JSONDecodeError, KeyError):
        return {"ok": False, "task_id": None, "error": "parse error"}


def send_message(message: str, target: str = "telegram") -> dict:
    """Send a message to a platform (via hermes send). Returns {ok, error}."""
    cmd = ["hermes", "send", "-t", target, message]
    result = _run(cmd, timeout=10)
    if not result["ok"]:
        return {"ok": False, "error": result["stderr"]}
    return {"ok": True, "error": None}


def webhook_subscribe(name: str, url: str) -> dict:
    """Register a webhook route for Ambient to POST catches to. Returns {ok, error}."""
    cmd = ["hermes", "webhook", "subscribe", name, "--url", url]
    result = _run(cmd)
    if not result["ok"]:
        return {"ok": False, "error": result["stderr"]}
    return {"ok": True, "error": None}
