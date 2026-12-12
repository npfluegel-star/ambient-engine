"""Prompt "what-works" intelligence over code_prompts: score each prompt's
outcome, surface which of your phrasings actually land, rank a best-prompts
library, and guide a rewrite. Read-only analysis.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict

from ambient.llm import ollama_client

_VERBS = {"add", "fix", "build", "make", "write", "create", "update", "refactor",
          "remove", "implement", "run", "change", "use", "check", "review", "test",
          "wire", "move", "rename", "set", "give", "show", "find", "look", "make",
          "split", "merge", "delete", "ship", "plan"}
_TARGET = re.compile(r"`[^`]+`|\b[\w./-]+\.\w{1,5}\b|/\w")
_DECOMP = re.compile(r"\b(step by step|first\b.{0,40}\bthen|1\.|2\.)")
_CONSTRAINT = ("only", "don't", "do not", "make sure", "without", "instead of",
               "keep", "must", "never", "avoid")


def features(text: str) -> dict:
    """A few cheap, interpretable signals about how a prompt is phrased."""
    t = (text or "").strip()
    low = t.lower()
    words = t.split()
    first = words[0].lower().strip(",.:") if words else ""
    return {
        "length": "terse" if len(words) < 8 else ("long" if len(words) > 40 else "medium"),
        "names_target": bool(_TARGET.search(t)),
        "imperative": first in _VERBS,
        "decomposed": bool(_DECOMP.search(low)),
        "is_question": t.endswith("?") or low.startswith(
            ("can you", "could you", "what", "why", "how", "does", "is ", "should")),
        "has_constraint": any(k in low for k in _CONSTRAINT),
    }


def _effective(p: dict) -> bool:
    return p["edits_after"] >= 1 and not p["corrected"] and p["errors_after"] <= 1


def _labeled_rows(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT text, edits_after, commands_after, errors_after, corrected "
        "FROM code_prompts WHERE text IS NOT NULL").fetchall()]


def what_works(conn: sqlite3.Connection, min_samples: int = 8) -> dict:
    """Effectiveness rate per phrasing feature, ranked by lift over your baseline."""
    rows = _labeled_rows(conn)
    if not rows:
        return {"baseline": 0.0, "n": 0, "patterns": []}
    base = sum(_effective(p) for p in rows) / len(rows)
    buckets: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # key -> [eff, total]
    examples: dict[str, str] = {}
    for p in rows:
        for k, v in features(p["text"]).items():
            key = f"{k}={v}"
            buckets[key][1] += 1
            if _effective(p):
                buckets[key][0] += 1
                examples.setdefault(key, p["text"][:120])
    patterns = []
    for key, (eff, tot) in buckets.items():
        if tot < min_samples:
            continue
        rate = eff / tot
        patterns.append({"pattern": key, "effective_rate": round(rate, 2),
                         "lift": round(rate - base, 2), "n": tot,
                         "example": examples.get(key)})
    patterns.sort(key=lambda x: -x["lift"])
    return {"baseline": round(base, 2), "n": len(rows), "patterns": patterns}


# Low-signal continuations/acks that inherit a later edit-burst — not real exemplars.
_FILLER = ("continue", "yes", "sorry", "ok", "okay", "go ", "yeah", "sure", "thanks",
           "perfect", "great", "nice", "cool", "do it", "keep going", "roll")


def best_prompts(conn: sqlite3.Connection, query: str | None = None,
                 limit: int = 15) -> list[dict]:
    """Your highest-outcome prompts (landed edits, not corrected) — the library.
    Filler continuations are filtered out so these are real, reusable exemplars."""
    sql = ("SELECT project, text, edits_after, errors_after FROM code_prompts "
           "WHERE corrected = 0 AND edits_after >= 1 AND errors_after <= 1 "
           "AND length(text) > 25")
    args: list = []
    if query:
        sql += " AND text LIKE ?"
        args.append(f"%{query}%")
    sql += " ORDER BY edits_after DESC LIMIT ?"
    args.append(limit * 4)
    out = []
    for r in conn.execute(sql, args).fetchall():
        t = r["text"].strip().lower()
        if len(t.split()) < 6 or any(t.startswith(m) for m in _FILLER):
            continue
        out.append(dict(r))
        if len(out) >= limit:
            break
    return out


_TIP = {
    "names_target=True": "name the specific file/symbol",
    "imperative=True": "lead with a clear action verb",
    "decomposed=True": "break it into explicit steps",
    "has_constraint=True": "state constraints (what NOT to do)",
    "length=terse": "keep it tight",
    "length=medium": "give enough detail to act on",
    "is_question=False": "give a directive, not an open question",
}


def _tips_from(patterns: list[dict], limit: int = 4) -> list[str]:
    """Top positive phrasing habits, at most ONE per feature family.

    `patterns` is lift-sorted, so the first member of a family seen is its best. Without the
    family guard both `length=terse` ("keep it tight") and `length=medium` ("give enough detail
    to act on") clear lift>0 and get emitted together — the injected line literally read
    "give enough detail to act on; keep it tight", which is not advice.
    """
    tips: list[str] = []
    seen_families: set[str] = set()
    for p in patterns:
        if p["lift"] <= 0 or p["pattern"] not in _TIP:
            continue
        family = p["pattern"].split("=", 1)[0]
        if family in seen_families:
            continue
        tip = _TIP[p["pattern"]]
        if tip in tips:
            continue
        seen_families.add(family)
        tips.append(tip)
        if len(tips) >= limit:
            break
    return tips


def measured_note(patterns: list[dict], baseline: float, n: int) -> str:
    """The parenthetical evidence line, COMPUTED — never a literal.

    This used to be the hardcoded string "measured: imperative +18%, open questions -15%,
    naming a file/function lifts results". Against live data those were +0.21 and -0.10, and
    `names_target=True` measured a lift of **-0.01** over n=3901 — i.e. the injected text
    asserted the opposite of what the same module computes. Never ship a number this function
    can contradict.
    """
    named = {"imperative=True": "imperative", "is_question=True": "open questions",
             "names_target=True": "naming a file/function", "decomposed=True": "explicit steps",
             "has_constraint=True": "stating constraints"}
    parts = []
    for p in patterns:
        label = named.get(p["pattern"])
        if not label or abs(p["lift"]) < 0.03:
            continue
        parts.append(f"{label} {p['lift']:+.0%}")
        if len(parts) >= 3:
            break
    if not parts:
        return ""
    return f" (measured on {n:,} of your prompts vs a {baseline:.0%} baseline: {', '.join(parts)})"


def rewrite_guidance(conn: sqlite3.Connection) -> tuple[list[str], list[str]]:
    """Top positive phrasing habits + a few of your best exemplar prompts."""
    ww = what_works(conn)
    tips = _tips_from(ww["patterns"])
    exemplars = [b["text"] for b in best_prompts(conn, limit=3) if b.get("text")]
    return tips, exemplars


_VAGUE = (" the thing", " it ", " that ", " stuff", " something", "whatever",
          " this thing", " the broken", " everything", " the issue", " the problem")


def _is_vague(text: str) -> bool:
    t = " " + text.lower().strip() + " "
    return any(v in t for v in _VAGUE)


_DISCUSSION_STARTS = ("do we", "should we", "should i", "what about", "is there",
                      "is it", "thoughts", "what do you think", "wdyt", "how do",
                      "how should", "any downside", "am i", "are we", "do you",
                      "can we", "what if", "why ", "what's", "whats", "would it",
                      "which ", "is this", "does ")


def _is_discussion(text: str) -> bool:
    """Question / meta-discussion (not a build task to optimize)."""
    t = text.strip().lower()
    return t.endswith("?") or any(t.startswith(s) for s in _DISCUSSION_STARTS)


def coach(conn: sqlite3.Connection, draft: str) -> dict:
    """Always-on prompt optimizer for the Claude Code UserPromptSubmit hook. For any
    substantive prompt it returns a directive (built from the user's measured
    what-works profile) that Claude reads via additionalContext: Claude opens its
    reply with '🎯 Optimized: …' and acts on the higher-payoff version. Skips acks /
    slash-commands. Instant — no LLM in the path. Returns {message: str | None}."""
    d = (draft or "").strip()
    if len(d) < 12 or d.startswith("/"):       # acks / slash-commands → skip
        return {"message": None}
    if _is_discussion(d):                       # questions / planning chat → skip
        return {"message": None}
    ww = what_works(conn)
    tips = _tips_from(ww["patterns"])
    tip_str = "; ".join(tips) if tips else \
        "verb-first, name the file/function, state a constraint"
    note = measured_note(ww["patterns"], ww["baseline"], ww["n"])
    message = (
        "[Ambient — optimize before acting] Rewrite the user's request into his "
        f"highest-payoff prompt style: {tip_str}{note}. Open your reply with "
        "ONE line — '🎯 Optimized: <the rewritten ask>' — so he sees it, then carry "
        "out THAT version. If his prompt is already strong, keep it and say 'already "
        "sharp'. If a key specific is missing, ask first."
    )
    return {"message": message}


# Canonical twin task template — MUST match train/prepare.py `TWIN_TEMPLATE` so the twin
# is SERVED exactly the way it's TRAINED (else it's queried out-of-distribution and the
# distillation never helps).
_TWIN_TEMPLATE = "{task}\n\nWrite it in the user's voice:"


def improve(conn: sqlite3.Connection, draft: str) -> dict:
    """Suggest a sharper version of a draft prompt from your learned habits. Order of
    backends depends on whether the twin has EARNED promotion on the eval (twineval):
    promoted → twin first; else a capable generic model first; else rule tips.
    SUGGESTION ONLY — never sends or runs anything."""
    from ambient.engine import retrieval, twineval
    from ambient.llm import twin_client

    tips, exemplars = rewrite_guidance(conn)
    # Exemplar prompts + the raw draft are unbounded — fit() them so they can't overflow
    # the small context window.
    ex = "\n".join(f"- {ollama_client.fit(e, 300)}" for e in exemplars)
    draft = ollama_client.fit(draft, 2000)
    tip_str = ", ".join(tips) or "verb-first, name the file/function, state a constraint"
    # Ground the rewrite in how the user actually writes (voice corpus) — tone only.
    voice = retrieval.retrieve(conn, draft, limit=4)
    voice_ref = "\n".join(f"- {v['text'][:160]}" for v in voice) or "(none)"
    system = ("You rewrite Claude Code prompts to be sharper and higher-payoff. Output "
              "ONLY the single rewritten prompt — no preamble, no quotes, no explanation, "
              "and NEVER copy the example prompts verbatim. Keep the user's intent.")
    user = (f"Habits that work for this user: {tip_str}.\nStyle reference (do NOT reuse "
            f"these words):\n{ex}\nHow the user actually writes (voice samples, for tone "
            f"only):\n{voice_ref}\n\nRewrite this prompt:\n{draft}")

    def _ollama():
        # Generic model, steered by the what-works profile; small tier (interactive).
        return ollama_client.reason(f"{system}\n\n{user}", tier="small")

    def _twin():
        # Serve the twin with the SAME template it was distilled on (not structured chat).
        task = (f"Rewrite this Claude Code prompt to be sharper and higher-payoff, "
                f"keeping intent: {draft}")
        return twin_client.generate(_TWIN_TEMPLATE.format(task=task), temperature=0.0)

    # Promote the twin to first ONLY once it beats the baseline on the eval.
    order = ([("twin", _twin), ("ollama", _ollama)] if twineval.is_promoted(conn)
             else [("ollama", _ollama), ("twin", _twin)])
    for by, fn in order:
        out = fn()
        if out and out.strip():
            return {"draft": draft, "improved": out.strip(), "applied": tips, "by": by}
    return {"draft": draft, "improved": None, "tips": tips,
            "note": "Models offline — apply these tips to sharpen it yourself."}
