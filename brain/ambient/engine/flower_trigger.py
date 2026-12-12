"""The daemon-side bloom trigger (The Flower, F2 — replacing the per-prompt text sensor).

The text-only sensor (`engine.substance`) scored 40% on the user's real asks BLIND — near chance — because his asks are
terse pointers into thread context ("continue", "run a new batch", "send it"): the substance lives in the thread, not
the sentence. A regex over the prompt cannot see it, and even the "obvious" long asks it CAN read are often long
QUESTIONS / STATUS-REPORTS / EMAILS that merely carry build-vocabulary (length is not substance) — the fast path there
was only 50% precise. See tests/fixtures_bloom_blind30.json for the frozen evidence.

So the bloom decision moves OFF the synchronous hook and onto the daemon, which already digests each stretch of
activity with model-grade understanding (it is what writes `situation`/`prior_action`). This sizes an incoming intent
USING that context:
  none → a lookup / question / status report / small continuation / a doc-or-email write-up (no swarm; don't touch it)
  bud  → a small real code change (1 builder + 1 critic)
  full → something substantive: a multi-part build, an overhaul, "add all these features", a system wired with tests

DEFAULT-DENY, fail-OPEN to `none`: Ollama down, an empty/garbage ask, an unparseable answer, or any size the model
didn't clearly name → `none` (no bloom). A false `none` is cheap (the user works normally); a false `full` spends real
tokens on a swarm with no human veto (the user chose fully-auto), so the trigger NEVER blooms on a failed or ambiguous
call — the budget ceiling + kill switch are the backstop, this is the first gate. Model-grade, off the hot path.
"""

from __future__ import annotations

import json
import sqlite3

from ambient.engine import substance

NONE, BUD, FULL = substance.NONE, substance.BUD, substance.FULL
_VALID = {NONE, BUD, FULL}

# The taxonomy is grounded in how the user actually drives (the blind-30 failure analysis): the model must resolve the
# TERSE POINTER using the context, and must NOT be fooled by length or build-vocabulary in a question/report/email.
_PROMPT = """You decide whether an autonomous build swarm ("the flower") should bloom for a developer's (the user's) next
message, and how wide. The user talks in TERSE pointers — the real substance is usually in WHAT THE AI JUST DID, not in his
words. Use the context to resolve his message.

Output STRICT JSON only: {{"size": "none"|"bud"|"full", "why": "<≤12 words>"}}. No prose outside the JSON.

SIZE MEANINGS:
- "none": a lookup, a QUESTION, a STATUS REPORT ("here are the logs", "it's running now"), a complaint, a request to
  write an EMAIL or a DOC, or a small continuation that is not itself a build. When unsure, choose "none".
- "bud": ONE small real code change — a single bug fix, one field, one wired toggle, one polish pass.
- "full": something SUBSTANTIVE — a multi-part build, an overhaul, "add all these features and scope it out", building
  and wiring a system, a design brainstorm on a substantial surface, kicking off / continuing a large in-flight build.

DO NOT be fooled by length or by build words appearing inside a question or a status report — a long QUESTION is
"none", a long "here are the build logs" report is "none". Judge the INTENT given the context, not the vocabulary.

WHAT THE AI JUST DID (the context):
{prior}

THE USER'S EXACT MESSAGE:
{user_move}
"""


def should_bloom(ask: str, prior_action: str = "", situation: str = "", *,
                 tier: str = "small", conn: sqlite3.Connection | None = None) -> dict:
    """Size the bloom for an incoming intent, USING thread context → {size, why, source}. Model-grade (Ollama),
    off the hot path. FAIL-OPEN to `none`: garbage/empty ask, Ollama down, unparseable/unknown answer → no bloom.
    `conn` is accepted for call-site symmetry but unused (the decision is context-in, not DB-in)."""
    from ambient.llm import ollama_client

    _ = conn
    t = str(ask or "").strip()
    if not t or len(t.split()) < 2:
        return {"size": NONE, "why": "empty/garbage ask", "source": "guard"}

    if not ollama_client.available():
        # Default-deny: no model → do not guess a bloom. Cheap miss; the daemon retries next pass when Ollama is up.
        return {"size": NONE, "why": "no model (fail-open to none)", "source": "fallback"}

    # Prefer the mined one-sentence `situation` as the lead context (it's what the user labelled against), falling back to
    # the raw prior turn. Bounded so it can't overflow the small context window.
    ctx = (situation or "").strip() or (prior_action or "")
    prompt = _PROMPT.format(prior=ollama_client.fit(ctx, 1400), user_move=ollama_client.fit(t, 800))
    out = ollama_client.reason(prompt, tier=tier, num_predict=48)
    if not out:
        return {"size": NONE, "why": "model returned nothing (fail-open)", "source": "fallback"}

    size, why = _parse(out)
    if size not in _VALID:
        return {"size": NONE, "why": "unparseable size (fail-open)", "source": "fallback"}
    return {"size": size, "why": why or "model", "source": "model"}


def _parse(out: str) -> tuple[str, str]:
    """Extract {size, why} from the model's text. Returns ("", "") if no valid JSON object is present so the caller
    fails open. Tolerant of leading/trailing prose despite the strict-JSON instruction."""
    try:
        start, end = out.index("{"), out.rindex("}") + 1
        d = json.loads(out[start:end])
    except (ValueError, json.JSONDecodeError):
        return "", ""
    size = str(d.get("size", "")).strip().lower()
    why = str(d.get("why", "")).strip()
    return size, why
