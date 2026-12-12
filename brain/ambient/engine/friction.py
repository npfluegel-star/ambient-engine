"""The friction-observer (v1) — mine the user's build transcripts for repeated AUTOMATABLE frictions.

The opportunity-detector keystone in its most earnable form (rung R1: notice + ask). A live data probe
showed the naive "most-frequent" surfaces NOISE ("keep going" 40×, screenshot pastes, bare `cd` spam);
the real automatable frictions are concrete (the `source setup-sqlcipher.sh` venv dance re-run every
command, "merge" workflows). So the ranking is `count × est_minutes × AUTOMATABILITY`, where automatability
down-weights noise and up-weights concrete scriptable patterns. Model-free (counting + heuristics).

Two signals from the transcripts:
  * command SEQUENCES — recurring n-grams of Bash command heads (catches the source-dance).
  * prompt INTENTS — recurring short prompts (candidate slash-commands), minus continuation/paste noise.

RANKING REPAIR (2026-07-29). The live top-20 was noise: `cd` adjacency in 14 of 20 slots and
`source -> source` / `source -> source -> source` at the top — the exact X->X iteration pattern the
docs claimed were filtered. 37 candidates sat un-verdicted since Jul 14 because the surfaced list was
not worth grading. Three rules now define "friction", in order:

  1. SHELL GLUE IS TRANSPARENT, NOT A PATTERN. `cd`/`ls`/`cat`/... are stripped from the head stream
     BEFORE n-gramming rather than merely down-weighted. Reason: Claude Code's Bash tool is stateless,
     so every command that needs a directory must prefix `cd` — `cd -> python3` is an artifact of the
     TOOL, not of how the user works. Excluding the pair outright would throw away the real adjacency;
     stripping reveals it (`cd python3 cd grep` -> `python3 -> grep`). Nothing containing `cd` can
     surface at all, which is what a human means by "cd is not friction".
  2. X -> X IS ITERATION, NEVER FRICTION. A repeated identical head (including `source -> source`)
     is dropped unconditionally — this is what the docs already promised. Head-level `source` also
     carries no actionable content: it does not say WHICH script, so "source -> source" is unbuildable
     as a tool. The venv dance still surfaces, correctly, as the DISTINCT pair `source -> python3`.
  3. FRICTION IS A HABIT, SO IT MUST RECUR ACROSS DISTINCT SESSIONS (>= _MIN_SESSIONS). A pattern
     hammered 30x inside one session is that session's task, not a standing cost worth building a
     tool for; the same pattern showing up in three separate sessions is.
  4. ONE WORKFLOW = ONE CANDIDATE. `grep->sed`, `sed->grep`, `grep->grep->sed`, `sed->grep->grep` and
     `grep->sed->grep` are the same friction seen five ways; left alone they flooded 20 slots with ~5
     distinct workflows. Command-sequence candidates are collapsed on the SET of heads involved,
     keeping the highest-scoring ordering as the representative, so the top-N is N *different*
     frictions — which is the whole point of a review queue.
"""

from __future__ import annotations

import json
import re
import shlex
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

from ambient.enrich import claude_code as cc

# command heads that are navigation/inspection noise, not a tool opportunity on their own. Includes
# shell KEYWORDS (`for`, `if`, ...): "for -> grep" names a loop, not a buildable tool.
_NOISE_CMDS = {"cd", "ls", "echo", "pwd", "clear", "cat", "head", "tail",
               "for", "if", "while", "until", "do", "then", "case", "{", "(", "[", "[["}
# A leading `VAR=value` assignment (`DB="$HOME/Library/..." sqlite3 ...`) is not the command — reading it
# as the head produced literal path fragments in the ranked list. Skip assignments to reach the real head.
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Wrappers that prefix the real command; the interesting head is what follows them.
_WRAPPERS = {"env", "sudo", "time", "nohup", "exec", "command", "nice", "xargs"}
# A plausible command name — anything else (a stray path fragment, a quote remnant) is not a head.
_CMD_NAME = re.compile(r"^[A-Za-z0-9_.@+-][A-Za-z0-9_.@+/-]*$")
# setup/boilerplate incantations — REPEATING one of these is real friction (make it persistent/a wrapper).
# Repeating a NON-setup command (node, grep, python) is just iteration/normal work, NOT a tool-opportunity.
_SETUP_CMDS = {"source", "export", "activate", ".", "conda", "nvm", "pyenv", "eval"}
# short prompts that are continuation/behavior (an autonomy issue), not a tool opportunity
_CONTINUATION = {"keep going", "continue", "go", "next", "proceed", "more", "keep going!",
                 "move forward", "yes", "ok", "go on", "keep it up", "merge it", "do it"}
_EST_SEC = {"command_seq": 8.0, "prompt_intent": 20.0}   # per-instance friction estimate
_MIN_COUNT = 4
# Friction is a HABIT: a pattern must recur across at least this many DISTINCT sessions to count.
# One session grinding a pattern 30x is that task, not a standing cost worth a tool.
_MIN_SESSIONS = 2


def _norm_prompt(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", " ".join((t or "").split()).lower())[:60].strip()


def _head(cmd: str) -> str:
    """The command actually being run: skip leading `VAR=value` assignments and wrapper prefixes
    (`env`, `sudo`, `time`) so the head is a real tool name, not a path fragment or a wrapper.

    Tokenized with shlex so a QUOTED assignment value containing spaces
    (`DB="$HOME/Library/Application Support/x.sqlite" sqlite3 ...`) stays one token — naive whitespace
    splitting leaked `Support/Ambient/ambient.sqlite";` into the ranked list as a command name."""
    try:
        toks = shlex.split(cmd or "", posix=True)
    except ValueError:                      # unbalanced quotes — fall back to whitespace
        toks = (cmd or "").split()
    for tok in toks:
        if _ASSIGN.match(tok) or tok in _WRAPPERS:
            continue
        return tok if _CMD_NAME.match(tok) else ""
    return ""


def _is_paste_noise(t: str) -> bool:
    return t.startswith("image") or "varfolders" in t or "screenshot" in t


def _scan(limit_files: int) -> dict[str, Any]:
    """Walk recent transcripts → recurring command-sequences + prompt-intents (with an example each).

    Also returns how many DISTINCT sessions each pattern appeared in (`seq_sessions` /
    `intent_sessions`) — the habit test in rule 3 of the module docstring."""
    cmd_seq: Counter = Counter()
    intents: Counter = Counter()
    seq_sessions: Counter = Counter()
    intent_sessions: Counter = Counter()
    seq_example: dict[tuple, str] = {}
    intent_example: dict[str, str] = {}
    files = sorted(cc.PROJECTS.glob("**/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    for f in files[:limit_files]:
        heads: list[str] = []
        session_intents: set[str] = set()
        try:
            for line in f.open(encoding="utf-8", errors="replace"):
                try:
                    m = json.loads(line)
                except json.JSONDecodeError:
                    continue
                msg = m.get("message")
                if not isinstance(msg, dict):
                    continue
                if m.get("type") == "assistant" and isinstance(msg.get("content"), list):
                    for b in msg["content"]:
                        if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Bash":
                            cmd = ((b.get("input") or {}).get("command") or "").strip()
                            head = _head(cmd)
                            if head:
                                heads.append(head)
                                seq_example.setdefault(("__cmd__", head), cmd[:120])
                elif m.get("type") == "user" and msg.get("role") == "user":
                    txt = cc._user_text(msg.get("content"))
                    # _is_real_prompt drops harness scaffold + system strings ("request interrupted",
                    # "api error", "<…", "caveat:") that otherwise leak in as fake intents.
                    if txt and cc._is_real_prompt(txt) and len(txt.split()) <= 8:
                        n = _norm_prompt(txt)
                        if n:
                            intents[n] += 1
                            session_intents.add(n)
                            intent_example.setdefault(n, txt[:120])
        except OSError:
            continue
        # Rule 1: shell glue (`cd`, `ls`, `cat`, ...) is TRANSPARENT — strip it from the stream before
        # n-gramming so the pattern underneath shows through instead of `cd` adjacency dominating.
        heads = [h for h in heads if h not in _NOISE_CMDS]
        # command 2- and 3-grams within the session
        session_seqs: set[tuple] = set()
        for size in (2, 3):
            for i in range(len(heads) - size + 1):
                seq = tuple(heads[i:i + size])
                cmd_seq[seq] += 1
                session_seqs.add(seq)
                seq_example.setdefault(seq, " && ".join(seq))
        for seq in session_seqs:
            seq_sessions[seq] += 1
        for n in session_intents:
            intent_sessions[n] += 1
    return {"cmd_seq": cmd_seq, "intents": intents,
            "seq_sessions": seq_sessions, "intent_sessions": intent_sessions,
            "seq_example": seq_example, "intent_example": intent_example}


def _seq_automatability(seq: tuple) -> float:
    """Is this sequence a real tool-opportunity? A sequence earns a score only if it is a WORKFLOW —
    DISTINCT meaningful commands run together (source→pytest, npm→git). Two hard exclusions, both
    fail-to-zero (rules 1 and 2 of the module docstring):

      * ANY shell glue in the sequence (`cd`, `ls`, `cat`, `echo`, ...) → 0.0. `cd` adjacency is an
        artifact of the stateless Bash tool, not of the user's workflow. (_scan strips glue before
        n-gramming, so this is a belt-and-braces floor for direct callers.)
      * The SAME head repeated (X→X, X→X→X — `source→source`, `node→node`, `grep→grep`) → 0.0. That is
        iteration, not friction, and a bare repeated head does not even name a buildable tool
        ("source→source" never says WHICH script). The venv dance still surfaces as `source→python3`.

    A workflow containing a SETUP incantation (source/export/conda/nvm — the thing a wrapper or a
    persistent shell would actually kill) scores 1.0; any other distinct workflow scores 0.6."""
    if not seq:
        return 0.0
    if any(h in _NOISE_CMDS for h in seq):                   # rule 1: shell glue is never friction
        return 0.0
    if len(set(seq)) == 1:                                   # rule 2: X -> X is iteration, never friction
        return 0.0
    return 1.0 if any(h in _SETUP_CMDS for h in seq) else 0.6


def _intent_automatability(intent: str) -> float:
    if intent in _CONTINUATION or _is_paste_noise(intent) or len(intent) < 3:
        return 0.0
    return 0.7   # a real recurring short intent → a slash-command candidate


def _collapse_orderings(cands: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rule 4 — one workflow, one candidate. Command-sequence candidates whose heads form the SAME SET
    (grep->sed / sed->grep / grep->grep->sed) are the same friction; keep only the best-scoring
    representative so the top-N is N DIFFERENT frictions. Expects `cands` already sorted best-first.
    Prompt-intents pass through untouched (a prompt has no ordering to collapse)."""
    seen: set[frozenset[str]] = set()
    out: list[dict[str, Any]] = []
    for c in cands:
        if c["kind"] != "command_seq":
            out.append(c)
            continue
        key = frozenset(c["pattern_text"].split(" -> "))
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out


def _suggest(kind: str, pattern: str) -> str:
    if kind == "command_seq":
        return f"a one-shot script / wrapper for: {pattern}"
    return f"a slash-command / automation for the recurring intent: \"{pattern}\""


def scan(conn: sqlite3.Connection | None = None, limit_files: int = 150,
         min_count: int = _MIN_COUNT, top: int = 20,
         min_sessions: int = _MIN_SESSIONS) -> list[dict[str, Any]]:
    """Detect + rank automatable frictions. Upserts into friction_candidates if `conn` given. Returns
    the ranked top-N candidates: {signature, kind, pattern_text, count, sessions, est_minutes, example,
    suggested_fix, score}. `min_sessions` is the habit test — how many DISTINCT sessions a pattern must
    appear in before it counts as standing friction rather than one task's grind."""
    s = _scan(limit_files)
    cands: list[dict[str, Any]] = []

    for seq, n in s["cmd_seq"].items():
        if n < min_count or s["seq_sessions"][seq] < min_sessions:
            continue
        auto = _seq_automatability(seq)
        if auto <= 0:
            continue
        pattern = " -> ".join(seq)
        est_min = round(n * _EST_SEC["command_seq"] / 60.0, 1)
        cands.append({"signature": f"command_seq:{pattern}", "kind": "command_seq",
                      "pattern_text": pattern, "count": n, "est_minutes": est_min,
                      "sessions": s["seq_sessions"][seq],
                      "example": s["seq_example"].get(seq, pattern),
                      "suggested_fix": _suggest("command_seq", pattern),
                      "score": n * est_min * auto})

    for intent, n in s["intents"].items():
        if n < min_count or s["intent_sessions"][intent] < min_sessions:
            continue
        auto = _intent_automatability(intent)
        if auto <= 0:
            continue
        est_min = round(n * _EST_SEC["prompt_intent"] / 60.0, 1)
        cands.append({"signature": f"prompt_intent:{intent}", "kind": "prompt_intent",
                      "pattern_text": intent, "count": n, "est_minutes": est_min,
                      "sessions": s["intent_sessions"][intent],
                      "example": s["intent_example"].get(intent, intent),
                      "suggested_fix": _suggest("prompt_intent", intent),
                      "score": n * est_min * auto})

    cands.sort(key=lambda c: -c["score"])
    cands = _collapse_orderings(cands)[:top]
    if conn is not None:
        from ambient.store import friction
        _prune_superseded(conn)
        for c in cands:
            friction.upsert(conn, c)
        _collapse_stored(conn)     # after the upsert, so fresh scores decide the survivor
        conn.commit()
    return cands


def _prune_superseded(conn: sqlite3.Connection) -> int:
    """Evict UN-VERDICTED command-sequence candidates the current rules would no longer emit.

    A re-scan can only refresh a signature it still produces, so rows from an older, noisier ranking sit
    in the queue at their last score forever. Only the two rules that are decidable from the stored
    pattern alone are applied — shell glue (rule 1) and X->X (rule 2), plus a sanity check that every
    head is a plausible command name. The distinct-sessions rule is NOT applied retroactively: session
    counts weren't stored, and guessing would delete rows that may well be real."""
    from ambient.store import friction

    friction.ensure(conn)
    doomed = []
    for r in conn.execute("SELECT signature, kind, pattern_text FROM friction_candidates "
                          "WHERE verdict IS NULL AND kind = 'command_seq'").fetchall():
        heads = tuple((r["pattern_text"] or "").split(" -> "))
        if _seq_automatability(heads) <= 0 or not all(_CMD_NAME.match(h) for h in heads):
            doomed.append(r["signature"])
    return friction.prune_unverdicted(conn, doomed)


def _collapse_stored(conn: sqlite3.Connection) -> int:
    """Apply rule 4 (one workflow = one candidate) to the STORED queue, not just this scan's output.

    Order-variants persisted by the pre-repair ranking (`sed -> grep`, `grep -> sed -> grep`) are never
    re-emitted now that the scan collapses them, so they'd linger in `/friction` beside their own
    survivor and re-create exactly the duplicate-flooding the collapse exists to prevent. A GRADED row
    always wins its set (the user already ruled on that workflow); otherwise the highest score survives."""
    from ambient.store import friction

    friction.ensure(conn)
    rows = conn.execute(
        "SELECT signature, pattern_text, score, verdict FROM friction_candidates "
        "WHERE kind = 'command_seq' "
        "ORDER BY (verdict IS NOT NULL) DESC, score DESC").fetchall()
    seen: set[frozenset[str]] = set()
    doomed = []
    for r in rows:
        key = frozenset((r["pattern_text"] or "").split(" -> "))
        if key in seen:
            if r["verdict"] is None:
                doomed.append(r["signature"])
            continue
        seen.add(key)
    return friction.prune_unverdicted(conn, doomed)
