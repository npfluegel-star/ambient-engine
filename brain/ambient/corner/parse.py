"""Parse a Claude Code session .jsonl into a Session (see detectors.Session).

Robust to malformed lines and to the several entry `type`s that appear in real
transcripts. Only extracts what the detectors need: tool_use calls (in order), real
user text prompts, permission-mode values, and cwd.
"""

from __future__ import annotations

import json
from pathlib import Path

from .detectors import Session, ToolCall

# user-entry text we do NOT count as a real the user prompt (system/harness injected)
_WRAPPER_PREFIXES = (
    "<system-reminder", "<command-", "<local-command", "Caveat:", "[Request interrupted",
    "<user-prompt-submit-hook", "This session is being continued", "<bash-",
)


def _extract_text(content) -> str | None:
    """Return the user's text if this looks like a real prompt, else None."""
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict):
                if b.get("type") == "tool_result":
                    return None  # tool results are not prompts
                if b.get("type") == "text" and b.get("text"):
                    parts.append(b["text"])
        text = "\n".join(parts)
    else:
        return None
    text = text.strip()
    if not text:
        return None
    if any(text.startswith(p) for p in _WRAPPER_PREFIXES):
        return None
    return text


def parse_session(path: str | Path) -> Session:
    path = str(path)
    sid = Path(path).stem
    s = Session(session_id=sid, path=path)
    idx = 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            idx += 1
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            t = o.get("type")
            if not s.cwd and o.get("cwd"):
                s.cwd = o["cwd"]
            if o.get("isSidechain") is True:
                s.is_sidechain = True
            if t == "permission-mode":
                val = o.get("permissionMode") or o.get("mode") or o.get("value")
                if val:
                    s.permission_modes.append(str(val))
            elif t == "assistant":
                for b in (o.get("message", {}).get("content") or []):
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        s.tool_calls.append(
                            ToolCall(name=b.get("name", ""), input=b.get("input") or {},
                                     idx=idx))
            elif t == "user":
                txt = _extract_text(o.get("message", {}).get("content"))
                if txt:
                    s.user_prompts.append(txt)
    return s
