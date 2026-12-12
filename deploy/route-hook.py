#!/usr/bin/env python3
"""Claude Code UserPromptSubmit hook — the ONE router that replaces five parallel injectors.

WHY: prompt-coach, bloom, judgment, dead-ends-inject and scout-inject all fired on every prompt, in
parallel, blind to each other, in no guaranteed order, for ~700-850 tokens of competing directives. Five
voices telling the session what to do first is not context, it's noise — and nothing measured whether any
of it landed. This hook makes ONE ranked decision instead:

    none   -> inject NOTHING (0 tokens). acks, <6 words, questions, lookups, slash-commands.
    plain  -> dead-ends only, and only if there are hits. ordinary work.
    cub    -> the cub-do directive. multi-step build, cwd is a git repo.
    flower -> the bloom directive (condensed from bloom-hook). large multi-part build / overhaul.

plus, budget permitting: a judgment-capture nudge (correction-shaped prompt) and scout ideas. Everything is
RANKED against a hard 250-token cap, and what the cap DROPPED is recorded — a silent cap is unauditable.

HEURISTIC-FIRST, NO MODEL ON THE PROMPT PATH. Imperative verb + code noun + word count + is-cwd-a-repo,
reusing engine/prompts.features() rather than inventing a second classifier. The brain on :8765 is an
optional enrichment seam only (see _brain_hint) and is OFF by default: it is a 0.8s tax whose one signal
(/coach returning None) duplicates checks this hook already makes locally.

FAILS OPEN, ALWAYS. The entire body is wrapped: any exception, timeout, malformed stdin or missing
dependency exits 0 with no output. A UserPromptSubmit hook that throws breaks every prompt on this machine.

LATENCY. When run under the brain venv (`~/ambient/brain/.venv/bin/python route-hook.py` — the
recommended cutover command) it does recall and the scoreboard write IN-PROCESS: no subprocess at all,
~0.2s worst case. Under a bare `python3` the ambient package is not importable (no httpx), so it degrades
to at most ONE blocking subprocess for recall, with the scoreboard write detached and never awaited.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

# Overridable so this file can run on a machine that is not the user's. Both are OPTIONAL at runtime:
# `_modules()` returns None and `recall()`/`log_decision()` no-op when they point nowhere, so a colleague
# with the hook but no Ambient gets routing with no recall and no scoreboard — degraded, never broken.
# Verified by running the hook under `env -i HOME=/tmp/fake` with no venv, DB or CLI present: exit 0,
# zero tracebacks, no path strings in the output.
_BRAIN_DIR = os.environ.get("AMBIENT_BRAIN_DIR") or os.path.expanduser("~/ambient/brain")
_AMBIENT = os.environ.get("AMBIENT_BIN") or os.path.expanduser("~/ambient/bin/ambient")

_CAP_TOKENS = 320          # hard ceiling on everything this hook may inject
#: Raised from 250 on 2026-07-29, when the scout directive was added. At 250 the scout block crowded out
#: the dead-ends block on cub routes — and dead-ends is one of the few blocks that COMPLETES its work
#: (it prevents re-attempting a known failure) rather than queuing it. Since a scout dispatch already
#: costs ~3k tokens, arguing about 70 more injected ones was straining a gnat while swallowing a camel.
_RECALL_FLOOR = 25         # don't pay for recall if fewer than this many tokens are left
_RECALL_TIMEOUT = 2.0      # subprocess fallback only; the in-process path is ~10ms
_BRAIN_TIMEOUT = 0.8

# ---------------------------------------------------------------------------- classification

#: Leading filler that hides the real verb. Stripped (repeatedly) before feature extraction so the
#: classifier sees the ask itself. Order-independent — applied in a loop until nothing more matches.
_LEAD = re.compile(
    r"^\s*(ok(ay)?|so|now|well|wait|hey|hi|alright|right|actually|then|and|but|also|please|pls"
    r"|go\s+ahead\s+and|lets|let's|let\s+us|i\s+want\s+(you\s+)?to|i'?d\s+like\s+(you\s+)?to"
    r"|yes|yeah|yep|sure|thanks|cool|nice|great|perfect"
    r"|can\s+(you|we|u)|could\s+(you|we|u)|would\s+(you|we|u)|will\s+(you|we|u)|maybe|just)\b[\s,:-]*",
    re.I)


def _strip_lead(text: str, max_rounds: int = 4) -> str:
    """Peel leading filler so the first REAL word is what gets classified. Bounded so a pathological
    prompt can't spin, and never returns empty — if stripping consumed everything, keep the original."""
    s = (text or "").strip()
    for _ in range(max_rounds):
        s2 = _LEAD.sub("", s, count=1).strip()
        if s2 == s or not s2:
            break
        s = s2
    return s or (text or "").strip()


#: A request wearing a question mark. "Can you ship and push everything to github so I can read it later?"
#: is work, not discussion — it must carry a real build verb, so "can you explain X?" stays a question.
_POLITE_REQUEST = re.compile(
    # Every verb here must be UNAMBIGUOUSLY verbal. `hook` was in this list and matched the noun in
    # "can you explain how the bloom hook decides to fire?" — turning a plain question into work.
    r"\b(can|could|would|will)\s+(you|we|u)\b.*?\b(add|build|write|create|fix|refactor"
    r"|implement|rename|ship|push|commit|deploy|migrate|install|generate)\b", re.I | re.S)

#: Continuations — "resume what we were already doing". Not an ack (they carry direction) and not new
#: work (they name no task). Measured on a held-out sample: 6 of 35 real prompts were continuations and
#: every one drew a full `plain` injection. Dead-ends about a task he isn't starting are pure noise.
_CONTINUATION = re.compile(
    r"^(?:just\s+)?(?:keep (?:going|moving|rolling)|carry on|continue|resume|pick(?:ing)? (?:it |this )?back up"
    r"|go (?:on|down|to|ahead)\b|next\b|onto the next|on to the next|hit the next|start \d)"
    r"|\b(?:go|move|head) (?:down|on)? ?to the next\b|\bthe next (?:portion|sequence|part|phase|one|step)\b"
    r"|\bnext (?:part|phase|sequence|step|one)\b|\bkeep going\b|\bpicking (?:this|it) back up\b", re.I)

_ACK = {"go", "continue", "retry", "yes", "no", "next", "ok", "stop", "y", "n", "yep", "sure", "roll",
        "keep going", "go ahead", "do it", "yeah", "nope", "k", "ship it", "thanks", "perfect", "nice",
        "great", "cool", "done", "proceed"}

# Harness-injected text (system reminders, task notifications, Stop-hook re-prompts, image placeholders)
# is never a user ask. Measured 2026-07-29: `Stop hook feedback:` appeared 5x in the last 150 prompts and
# `[Image: original WxH…]` recurs on every pasted screenshot — both were drawing a ~165-token `plain`
# injection on top of text the harness had already written, which is the competing-directive problem this
# hook exists to end.
_INJECTED = re.compile(
    r"(^\s*<)|(\btool-use-id\b)|(<task-notification)|(<system-reminder)"
    r"|(^\s*stop hook feedback\s*:)|(^\s*\[image:)|(^\s*\[ambient\s*—)"
    r"|(^\s*\[harness:)|(^\s*<local-command)", re.I)

# Read-only asks: a first word that means "tell me", not "change something".
_LOOKUP = {"show", "list", "read", "find", "search", "explain", "summarize", "summarise", "print",
           "cat", "open", "tell", "describe", "look", "status", "recall", "compare", "count",
           # measured misses, 2026-07-29: "Pull up the md file so I can read it" drew a plain injection
           "pull", "grab", "bring", "view", "display", "check", "diff", "inspect", "walk"}

# Large multi-part work — the flower's territory (wording tracks bloom-hook's "full" bucket).
_FLOWER = re.compile(
    r"\b(overhaul|re-?architect|rewrite (?:the |this |it )?(?:whole|entire|from scratch)?"
    r"|from scratch|end[- ]to[- ]end|across the (?:whole|entire|codebase)|whole (?:stack|system|codebase|repo)"
    r"|entire (?:stack|system|codebase|repo)|audit everything|audit all|everything\b.*\baudit"
    r"|ground[- ]?up|migrate the|full (?:rebuild|refactor|audit)|multi-?part)\b", re.I)
# `redesign` was in the list above and fired on "See if you can be more creative with the redesign" —
# a single-thread iteration on one deck. Removed; the CONCURRENCY signals below carry the route instead.

# How the user actually asks for parallel work, measured over 260 of his real prompts. The common thread is
# PLURALITY — several variants, several parts, several sources — not the word "parallel" (he says it once).
# These are what make a flower a flower; the old pattern only knew software-overhaul vocabulary, so it
# fired 0 times on 26 real prompts.
#: The nouns that make a plural mean VARIANTS. Without this restriction "cap the note at three parts"
#: and "these 4 files" read as concurrency — measured, both bloomed a flower.
_VARIANT = (r"riffs?|options?|versions?|variants?|designs?|approaches|directions?|angles?|layouts?"
            r"|styles?|mockups?|decks?|charts?|passes|takes|treatments?|concepts?")

_CONCURRENT = re.compile(
    r"\bin parallel\b|\bparallel (?:look|run|version|pass|agents?|track)"
    rf"|\b(?:a few|some|several|multiple|a couple|3|three|4|four|5|five)\s+"
    rf"(?:other |more |completely |totally |new |fresh |alternate |alternative |different )*(?:{_VARIANT})\b"
    rf"|\b(?:different|other|alternate|competing)\s+(?:{_VARIANT})\b"
    rf"|\bout of all of\b|\ball of the\s+(?:{_VARIANT})\b|\beach (?:deck|slide|one|variant|version)\b"
    r"|\ball (?:three|four|five) of\b"
    r"|\bmini rotation\b|\bside[- ]by[- ]side\b|\bmerge the best\b|\bbest of (?:all|these|both)\b"
    r"|\bat the same time\b|\bfan out\b|\bconcurrently\b", re.I)

# An audit is a flower when it SWEEPS. "audit the deck" is one job; "audit everything / all the tools /
# where all of this is at" is many, and those are the ones he actually wants fanned out.
# `review` is deliberately excluded: "updated for my review" is a noun, and it bloomed a flower.
_WIDE_AUDIT = re.compile(
    r"\b(audit|sweep|inventory|survey)\b"
    r"[^.]{0,80}\b(all|every|everything|each|whole|entire|across|tools?|stack|workflows?|codebase)\b"
    r"|\b(all|every|everything|each|whole|entire)\b[^.]{0,60}\b(audit|sweep|inventory)\b", re.I)

_AUDIT_WORD = re.compile(r"\b(audit|sweep|inventory|survey|take stock)\b", re.I)
#: An audit's scope can be stated OPEN-ENDEDLY instead of with a scope word, and those are still sweeps:
#: "do an audit of where we stand now, what the full loop looks like, what value we get from phase 4 … etc."
#: names no `all`/`every`/`stack`, so _WIDE_AUDIT missed it — yet it is plainly several independent lines of
#: enquiry. Two open-ended markers, either of which counts: a trailing `etc` (an explicitly unfinished list)
#: or two-plus embedded interrogatives (an audit asking several different questions at once). "audit the
#: deck" has neither and stays one job, which is the distinction that matters.
_ETC = re.compile(r"\betc\b", re.I)
_EMBEDDED_Q = re.compile(r"\b(what|where|how|which|whether)\b", re.I)


def _open_ended_audit(text: str) -> bool:
    if not _AUDIT_WORD.search(text or ""):
        return False
    return bool(_ETC.search(text)) or len(_EMBEDDED_Q.findall(text or "")) >= 2

# Code nouns — evidence the imperative is aimed at this repo, not at prose or a calendar.
# `.md` is deliberately ABSENT. Measured 2026-07-29: "…I think I jump next into narrative.md next" routed
# to `cub` — the heaviest injection — because a markdown filename read as a code noun. The user writes about
# .md files constantly (TALK.md, NARRATIVE.md, MEMO.md); prose is the default meaning of a .md path, and a
# genuine build touching one still routes `plain`, which keeps dead-ends.
#
# The second group is INFRA vocabulary, added 2026-07-29. The first list was file-and-language nouns
# (module, class, endpoint, migration) — the words you use when the change is IN a source file. Half of
# The user's code work is one layer out: auth, gates, allowlists, queues, crons, actuators. Measured miss:
# "close the caller-auth gap and add the actuator allowlist" is unmistakably two code changes and matched
# NOTHING, so the cub path (which requires a code noun plus a repo) could never see it. Every word added
# names a mechanism that only exists in software — none of them is a word the user uses about a deck or a memo,
# which is the bar that keeps `.md` and `review` out of these lists.
_CODE_NOUN = re.compile(
    r"`[^`]+`|\b[\w./-]+\.(?:py|ts|tsx|js|jsx|swift|rs|go|sql|sh|json|toml|yaml|yml)\b"
    r"|\b(test|tests|hook|hooks|module|function|class|method|endpoint|schema|migration|api|cli|script"
    r"|store|table|column|branch|commit|pr|bug|regression|refactor|typing|lint|suite|server|route|router"
    r"|parser|import|package|venv|build|deploy|config|repo"
    r"|allow-?list|deny-?list|white-?list|black-?list|auth|oauth|token|credential|secret"
    r"|guardrail|middleware|daemon|launchd|cron|queue|webhook|throttle|rate-?limit|backfill"
    r"|actuator|mcp|fixture|shim|adapter|wrapper|telemetry|scoreboard|subprocess|stdin|stdout)\b", re.I)

# The user's work is mostly NOT code. Measured over 260 of his real prompts: decks, charts, memos, cohort
# analysis, .md findings — and `cub` demanded a code noun AND a git repo, so "Lock it in and build the
# pptx" matched nothing and cub recall sat at 3/9. These are the artifacts he actually asks for. They
# count as a target for routing, but they are NOT code nouns — a deck edit shouldn't imply a repo.
_ARTIFACT_NOUN = re.compile(
    r"\b(pptx|deck|decks|slide|slides|chart|charts|graph|mockup|mockups|pdf|png|jpe?g|artifact"
    r"|dataset|cohort|campaign|analysis|figure|palette|logo"
    r"|spreadsheet|csv|notebook|dashboard|template)\b", re.I)

_QUESTION_WORD = {"what", "why", "how", "when", "where", "who", "which", "whose", "does", "did", "is",
                  "are", "was", "were", "can", "could", "should", "would", "will", "am", "do", "any"}

# ------------------------------------------------------------------ pointer prompts
#
# THE MEASURED PROBLEM. Two independent labelers, working blind from the same frozen route definitions,
# each arrived at the same conclusion about roughly 1 in 6 of the user's real prompts:
#
#   "A continuation is a POINTER, and its route is entirely a property of the referent,
#    which is not in the text."
#
# "Take it to the next level" is `plain` after a one-line fix and `heavy` after a demo build. The two
# labelers agreed 88.3% overall (kappa 0.82) but disagreed on exactly these, and every disagreement had
# been pre-flagged not-confident. So this is not a rule that was written badly — it is a question the
# prompt text cannot answer, and no amount of rule-writing fixes it.
#
# THE FIX IS FREE, which is why it is worth doing. The MAIN AGENT already holds the whole conversation;
# the tool-scout is a fresh subagent handed only the request, so it is the only party that is blind. The
# hook therefore does NOT read the transcript — it just asks the main agent to pass the referent along.
# Cost: one extra sentence, and only on the ~1-in-6 prompts that need it.

#: Anaphora with no antecedent in the sentence — "it", "this", "that", "them", "both", "the list".
_ANAPHOR = re.compile(
    r"\b(it|this|that|these|those|them|they|both|one|two|three|again|the\s+(list|rest|others?|same)"
    r"|the\s+(first|second|third|next|last)|another|more)\b", re.I)

#: Bare continuations — no referent at all, not even a pronoun. These are pointers by construction.
_CONTINUATION = re.compile(
    r"^\s*(keep\s+going|carry\s+on|continue|proceed|go\s+on|go\s+ahead|next|resume|carry\s+it\s+on"
    r"|same\s+again|once\s+more|one\s+more\s+time|another\s+(pass|round|go)"
    r"|(take|bring)\s+it\s+(to\s+the\s+next\s+level|further|up)|go\s+bigger|do\s+it)\b", re.I)


#: Something the prompt says will be PRODUCED. When one of these is named, the route is settled whatever
#: the pronoun points at: "put it in a clean file" is one artifact regardless of what `it` is. This is the
#: distinction the first version of `_is_pointer` got wrong — it tested for a pronoun, when the real test
#: is whether the referent would CHANGE THE ANSWER.
_OUTPUT_NOUN = re.compile(r"\b(file|files|doc|docs|document|report|memo|note|notes|page|write-?up"
                          r"|summary|draft|readme|folder|directory)\b", re.I)

#: A filesystem path — the marker of a DELEGATED spec, whose referent is on disk rather than in the
#: conversation. Absolute paths and `~/`-relative ones; deliberately not bare relative names, which are
#: indistinguishable from ordinary words.
_PATH = re.compile(r"(?:^|\s)(?:/[\w.-]+){2,}|~/[\w./-]+")


def _is_pointer(prompt: str) -> bool:
    """True when the ask REFERS to work described elsewhere and the reference is LOAD-BEARING.

    Narrow on three axes, because a false positive spends tokens on a prompt that did not need them and
    dilutes a directive whose whole value is being rare:

      * SHORT ONLY. A long prompt containing "it" almost always also names its subject.
      * NO NAMED TARGET. "fix the parser" names the thing; the referent is right there.
      * NOTHING NAMED AS PRODUCED. "put it in a clean file" and "push it" both carry a pronoun, but the
        first names an artifact and the second is self-sufficient transport — in neither case does
        knowing what `it` is change the route. Only prompts where it WOULD qualify.
    """
    s = _strip_lead(prompt or "")
    if not s or len(s.split()) > 14:
        return False
    if _CODE_NOUN.search(s) or _ARTIFACT_NOUN.search(s) or _OUTPUT_NOUN.search(s):
        return False
    # A DELEGATED SPEC ("read /tmp/prompt_t4.txt and follow it") points at a FILE, not at the
    # conversation. The main agent cannot quote a referent it has not read, so the clause would spend
    # tokens asking for something nobody has. Two near-identical such prompts also split on the
    # `_OUTPUT_NOUN` check above — one said "read the file", one gave a bare path — and near-identical
    # prompts behaving differently is the exact contradiction class engine/route_labels.py exists to
    # catch. Excluding the whole shape settles both.
    if _PATH.search(s):
        return False
    return bool(_CONTINUATION.match(s) or _ANAPHOR.search(s))

#: WH-INTERROGATIVES and the auxiliaries they invert with. Used by _sentence_question below.
_WH = {"what", "why", "how", "when", "where", "who", "whose", "which"}
_AUX = {"is", "are", "was", "were", "am", "be", "been", "do", "does", "did", "can", "could", "should",
        "would", "will", "shall", "has", "have", "had", "might", "must"}
#: Subject pronouns. A WH word followed IMMEDIATELY by one of these is a free relative or an embedded
#: clause, not a question: "what I want is a clean folder", "I know how it works", "what we did there".
_SUBJ_PRON = {"i", "you", "we", "they", "he", "she", "it", "that", "this", "there", "these", "those",
              "everything", "nothing", "someone", "somebody"}
#: Degree/manner adverbs that can FRONT a wh-phrase without governing it ("Exactly which folder…").
#: Only the ones `_LEAD` does not already peel — it owns ok/so/now/wait/just/also/actually/and/but.
#: `what if` / `how about` — the two WH constructions that PROPOSE rather than interrogate.
_PROPOSAL = {"if", "about"}
_FRONT_ADVERB = {"exactly", "really", "specifically", "precisely", "honestly", "roughly", "quickly",
                 "again", "basically", "generally", "broadly", "ultimately", "curious"}


def _sentence_question(text: str) -> bool:
    """Does ANY clause in the prompt ASK something?

    The symmetric counterpart to `_sentence_directive`, and it was simply never written. `is_discussion`
    tests a trailing `?` plus the FIRST word of the whole prompt, and `_QUESTION_WORD` is read off the
    first word too — so a question in a later clause was invisible. `_strip_lead` makes it worse by
    design: it peels "Ok"/"Wait"/"Yes", so "Ok this looks good. What would the +25% be on this?" lands on
    "this" and the actual ask in sentence two is never seen. Measured: 4 of the 8 `none`->`plain` leaks on
    the v4/cold sets are exactly this shape, and each one costs a full ~165-token injection on a turn
    where the user asked a question.

    A clause is interrogative when a WH word HEADS it and INVERTS with an auxiliary — "where IS the
    script", "which folder AM I adding", "what ARE the ways". Three properties keep it from firing on
    ordinary prose, and each is structural rather than a list of phrases:

      * the WH word must head its clause (at most one frontable adverb may precede). An EMBEDDED
        interrogative always has a governor — "I don't know WHICH fix is better", "make it show WHAT is
        happening" — and a governor needs at least a verb, usually a subject too, so it can never sit at
        offset 0 or 1. That is why the offset test works, and why it is not merely a magic number.
      * the token right after the WH may not be a subject pronoun, which is what a free relative looks
        like ("what I want is…", "how it works").
      * an auxiliary must appear within the next few tokens — the inversion itself. A declarative
        WH-phrase has no inverted auxiliary.

    Callers must keep the DIRECTIVE guard ahead of this: a prompt that both orders and asks is work.
    """
    for raw in re.split(r"[.!?\n;,]+", text or ""):
        w = [t.lower().strip(",.:;!?\"'()") for t in _strip_lead(raw).split()]
        i = 1 if (w and w[0] in _FRONT_ADVERB) else 0
        if len(w) <= i or w[i] not in _WH:
            continue
        rest = w[i + 1:]
        if not rest or rest[0] in _SUBJ_PRON:
            continue
        if w[i] in {"what", "how"} and rest[0] in _PROPOSAL:
            # "what if we frame this for tech", "how about we merge first" — a PROPOSAL in question form.
            # There is no inverted auxiliary in the construction, so the inversion test below cannot see
            # it, and it is deliberation either way: exactly what the question gate exists to keep quiet.
            return True
        if any(t in _AUX for t in rest[:4]):
            return True
    return False

# `github`/`monorepo`/`repo` are DESTINATIONS and `push`/`ship` are TRANSPORT — both removed
# 2026-07-30. They made "Can you ship and push everything to github" route to
# `cub:imperative+create+artifact`, and cub precision on held-out was 1/4 as a result. Pushing moves an
# artifact that already exists; it produces nothing a reviewer can judge against acceptance criteria,
# which is what cub is for. `push`/`ship` stay in _BUILD_VERB (still build-ish for the coupled-changes
# signal), just not artifact-CREATING on their own.
# The cub/plain border on artifacts is CREATE vs MODIFY. "build the pptx" / "push it to the monorepo"
# produce something checkable and are worth a worker->critic->reviewer loop; "quickly change slide 2 to
# light blue" is a one-line tweak and routing it to cub is the false positive that makes a router annoying.
_CREATE_VERB = re.compile(r"\b(build|create|generate|make|write|produce|assemble|compile"
                          r"|publish|export|draft|implement|set up|stand up)\b", re.I)

#: ONE source of truth for build verbs. There were two divergent lists — `_BUILD_VERB` and `_VERBAL` —
#: and they disagreed: _VERBAL had push/close/clean/land/deploy/install/hook that _BUILD_VERB lacked, and
#: save/store had been added to only _BUILD_VERB. Measured consequence: "save this in a clean file and
#: then also push this to the repo" showed ONE verb to each list (save to one, push to the other), so the
#: coupled-verbs path — which needs two — could never fire, and cub recall on cold read 0/6.
#: Two lists that must agree will not stay agreeing. Derive both from this.
WORD_B = chr(92) + "b"   # a literal \\b; written this way because an earlier edit wrote
                         # \\b into a non-raw string and Python read it as \\x08 (backspace),
                         # which silently made _BUILD_VERB match nothing at all.
_BUILD_VERBS = (r"fix|add|build|write|create|update|refactor|implement|remove|delete|wire|rename|ship"
                r"|change|migrate|harden|replace|port|extend|split|merge|generate|produce|draft|export"
                r"|render|assemble|compile|publish|commit|push|save|store|close|clean|land|deploy"
                r"|install|hook")

_BUILD_VERB = re.compile(WORD_B + "(" + _BUILD_VERBS + ")" + WORD_B, re.I)
#: `save`/`store` added 2026-07-30. Removing destinations from _ARTIFACT_NOUN correctly stopped
#: "push to github" being read as creation, but it took cub recall on cold from 3/7 to 0/7 — because
#: "save this in a clean file and then also push this to the repo" had only ONE build verb (`push`), so
#: the coupled-verbs path could not fire. Two distinct operations IS multi-step by cub's definition, and
#: that is the signal those prompts actually carry. A lone `save` cannot route cub; the path needs two.
#: `commit` was missing from the build verbs while `push` was present, which is arbitrary — "push and
#: commit" is one of the most common shapes in the corpus and only half of it was legible.

#: Words that, immediately in front of a build verb, mean the verb is being used as a NOUN. "the stats of
#: the CHANGES", "a bunch of little FIXES", "for my REVIEW" — the same token, zero work implied. Without
#: this guard the coupled-changes signal below counts "update the md ... the changes in each category" as
#: two build verbs and routes a plain edit to cub.
_NOUNY_BEFORE = {"the", "a", "an", "this", "that", "these", "those", "my", "your", "our", "its", "his",
                 "her", "their", "some", "any", "all", "more", "of", "no", "each", "every", "other",
                 "another", "few", "many", "big", "small", "little", "last", "next", "same", "own"}

#: Verb-shaped tokens that are usually nouns in the user's writing, so they only count when they LEAD a clause.
_VERBAL = re.compile(
    r"(?:^|[.;:!?\n]\s*|\b(?:and|then|also|but|plus|or|to|please|now|first|next|,)\s+"
    # A polite request is an imperative in polite clothing — the router already treats it that way
    # via _POLITE_REQUEST. Without this, "can you SAVE this and then also PUSH it" showed only one
    # verb, so the coupled-verbs path could not fire on the single most common way the user asks.
    r"|\b(?:can|could|would|will)\s+(?:you|we|u)\s+)"
    rf"({_BUILD_VERBS})\b", re.I)


#: A NAMED target — a backticked symbol, a dotted filename, or a path. Mirrors `engine/prompts._TARGET` but
#: kept local so the degraded interpreter (bare python3, no `ambient` import) answers identically; the
#: fallback `features()` does not compute names_target at all.
_NAMED_TARGET = re.compile(r"`[^`]+`|\b[\w./-]+\.\w{1,5}\b|/\w")

#: Verbs that, at the head of a clause, mean an ORDER was given. Kept as a set of exact leading tokens
#: rather than a search, so "should we split…" (deliberation) can never read as "split…" (a command).
_DIRECTIVE_VERBS = {"add", "fix", "build", "make", "write", "create", "update", "refactor", "remove",
                    "implement", "change", "wire", "rename", "split", "merge", "delete", "ship", "port",
                    "extend", "harden", "replace", "migrate", "commit", "push", "clean", "close", "land",
                    "deploy", "install", "generate", "produce", "publish", "export", "render", "draft"}


#: TRANSPORT verbs — they move something that already exists rather than producing anything a reviewer
#: could judge. Two coupled verbs cannot distinguish "save this in a file and then also push it" (cub)
#: from "ship and push everything to github" (plain) — both have two. What separates them is whether ANY
#: of the coupled verbs produces. So the coupled path requires at least one non-transport verb.
_TRANSPORT_VERBS = {"push", "ship", "commit", "merge", "deploy", "publish", "land"}

def _verbal_builds(text: str) -> set[str]:
    """The distinct build verbs used AS VERBS in `text`.

    Two things are being separated: `change` the verb from "the changes" the noun, and a verb that opens a
    clause from one buried mid-phrase. A build verb only counts when something clause-initial precedes it
    (start of string, a sentence break, or a coordinator) and the token before it is not a determiner.
    """
    out: set[str] = set()
    low = (text or "").lower()
    for m in _VERBAL.finditer(low):
        verb = m.group(1)
        before = low[:m.start(1)].rstrip().split()
        if before and before[-1].strip(",;:") in _NOUNY_BEFORE:
            continue
        out.add(verb)
    return out


def _sentence_directive(text: str) -> bool:
    """Does ANY sentence in the prompt give an order?

    `imperative` was read off the FIRST clause only, so a directive in a later sentence was invisible:
    "before you continue on with the next part of the three, clean up, push and commit to github" and
    "make the dashboard show my build stats. Also I don't know if the prompt thing is showing up?" both
    read as non-imperative — the first because the preamble owns the opening, the second because a trailing
    question turned the whole prompt into discussion. The ask is not always the first thing said.

    The clause must OPEN with the verb. An earlier version accepted a build verb anywhere in the first four
    words and turned "should we split the router into two hooks?" into a command — deliberation is not an
    order, and that is precisely the distinction the question gate exists to draw.
    """
    for raw in re.split(r"[.!?\n;,]+|\band then\b|\band also\b|\band\b|\bthen\b", text or "", flags=re.I):
        w = _strip_lead(raw).split()
        if not w:
            continue
        h = w[0].lower().strip(",.:;")
        if h in _DIRECTIVE_VERBS:
            return True
        # `do` is both an auxiliary and one of the user's commonest imperatives, and `classify` already draws
        # the line on the opening word: "do we…" is a question, "do a full audit of the tools" is an order.
        # It has to be drawn HERE too. `_sentence_question` (added alongside this) sits UPSTREAM of every
        # flower signal and is guarded only by `directive`, so while "Do another audit, where are we at,
        # what needs to be done" read as non-directive, the buried "where are we at" sent a wide audit —
        # the flower's whole reason for existing — to `none`. Measured: two flower cases regressed exactly
        # this way before this clause existed.
        if h == "do" and len(w) > 1 and w[1].lower().strip(",.:;") not in _DO_SUBJECTS:
            return True
    return False


#: AN IMPERATIVE CLAUSE HAS NO SUBJECT. That one fact is what makes "is there an ask here?" decidable
#: without a verb lexicon, and a verb lexicon is exactly what cannot be written: the real asks in the user's
#: corpus head their clauses with `restart`, `confirm`, `profile`, `redline`, `redeploy`, `narrow`,
#: `download`, `spin up`, `kill`, `hit` — an open-ended tail no list will ever finish. The complement is
#: CLOSED, though: the words that can occupy the subject slot (or that can't head a verb phrase at all)
#: are function words, and there are only so many of them. So instead of asking "is this head a work
#: verb?" — unanswerable — ask "does this clause have a subject, or otherwise refuse to be an order?"
#:
#: Groups, each here for a stated reason:
#:   pronouns / determiners / quantifiers  -> the clause has an explicit SUBJECT ("I added…", "the deploy
#:                                            script keeps dying…", "everything seems good")
#:   auxiliaries and modals                -> subject-aux inversion, i.e. a yes/no QUESTION ("Is there…")
#:   WH words                              -> an interrogative or a free relative, never an order
#:   subordinators / prepositions          -> a dependent clause, whose head verb is elsewhere
#:   interjections and discourse markers    -> throat-clearing `_strip_lead` did not own
#:   `let` / `lets`                        -> hortative, not a directive at the artifact ("let me know if…")
_NON_IMPERATIVE_HEAD = {
    # subjects: pronouns and possessives
    "i", "you", "we", "they", "he", "she", "it", "me", "us", "them", "him", "her", "my", "mine", "your",
    "yours", "our", "ours", "their", "theirs", "its", "his", "hers", "myself", "itself",
    # subjects: determiners, quantifiers, numerals, ordinals
    "the", "a", "an", "this", "that", "these", "those", "all", "both", "most", "some", "any", "no", "none",
    "every", "each", "another", "other", "others", "more", "less", "fewer", "few", "many", "much", "one",
    "two", "three", "four", "five", "first", "second", "third", "next", "last", "same", "such", "half",
    # subjects: existential and indefinite pronouns
    "there", "everything", "nothing", "something", "anything", "everyone", "someone", "anyone", "nobody",
    "somebody", "anybody", "everybody",
    # auxiliaries and modals -> subject-aux inversion, i.e. a question
    "is", "are", "was", "were", "am", "be", "been", "being", "does", "did", "can", "could", "should",
    "would", "will", "shall", "has", "have", "had", "might", "must", "may", "aint",
    # interrogatives
    "what", "why", "how", "when", "where", "who", "whom", "whose", "which", "whether",
    # subordinators and prepositions -> a dependent clause
    "if", "while", "since", "because", "though", "although", "unless", "until", "after", "before",
    "for", "from", "with", "without", "in", "on", "at", "by", "as", "than", "to", "into", "onto", "about",
    "besides", "except", "per", "via", "given", "unlike", "despite",
    # discourse markers, interjections, hedges
    "so", "but", "and", "or", "then", "also", "plus", "however", "otherwise", "anyways", "anyway",
    "maybe", "probably", "possibly", "honestly", "basically", "actually", "exactly", "really", "still",
    "already", "almost", "just", "only", "even", "yeah", "yes", "no", "nope", "nah", "ok", "okay", "k",
    "cool", "nice", "great", "perfect", "thanks", "sure", "wait", "well", "hmm", "huh", "idk", "sorry",
    "like", "now", "today", "tomorrow", "yesterday", "here", "hopefully", "obviously", "clearly",
    # hortative, not a directive at the artifact
    "let", "lets",
    # STASIS verbs. "just keep it without the API key", "leave the rest for later", "hold off on that"
    # are orders to change NOTHING, and an order to preserve the status quo has nothing to inject
    # about — no build, no problem. They are grouped with the non-asks for that reason, not because
    # they are not verbs.
    "keep", "leave", "stay", "hold", "wait", "pause", "skip", "ignore", "disregard",
}

#: `do` is BOTH an auxiliary and one of the commonest imperatives the user uses. `classify` already draws this
#: line for the opening word — "do we…" is a question, "do a full audit of the tools" is an order — so the
#: same test is reused here rather than a second, divergent one.
_DO_SUBJECTS = {"we", "you", "i", "it", "they", "that", "this", "these", "those", "u"}

#: Clause boundaries for the ask test: sentence terminators, semicolons, commas, and coordinators. Same
#: shape as `_sentence_directive`'s splitter, because it is asking a variant of the same question.
_CLAUSE_SPLIT = re.compile(r"[.!?\n;,]+|\band then\b|\band also\b|\band\b|\bthen\b|\bbut\b|\bhowever\b",
                           re.I)

#: URLs, emails and bare domains are FULL OF clause punctuation, and splitting inside one manufactures
#: clauses out of its fragments. Measured on v4: "…recieved into my me@personal.example inbox…" split
#: at the dots into "recieved into my me@personal" + "com inbox", and "the url is
#: https://my-app.example-host.dev/" split into a clause headed by "example-host" — two pure status
#: reports that drew a full injection because a hostname looked like an imperative. Blanked before
#: splitting, not stripped, so surrounding word boundaries survive.
_URLISH = re.compile(r"\b(?:https?://|www\.)\S+|\b[\w.+-]+@[\w-]+\.[\w.-]+\b"
                     r"|\b[\w-]+\.(?:com|org|net|io|ai|dev|app|vc|co|gov|edu)\b", re.I)

#: `-ed` heads are past tense or participles, never imperatives — the same morphological argument as
#: `-ing`. These are the genuine imperative verbs that merely END in those letters, so the rule does not
#: swallow them. Without the rule, "I got the email sent and recieved into my inbox" reads as an order.
_ED_IMPERATIVES = {"seed", "feed", "embed", "proceed", "exceed", "speed", "shed", "spread", "succeed",
                   "bleed", "breed", "heed", "reed"}


def _clause_is_an_order(clause: str) -> bool:
    """Could this clause be an imperative — a verb phrase with no subject?"""
    w = _strip_lead(clause).split()
    if not w:
        return False
    h = w[0].lower().strip(",.:;!?\"'()-")
    if not h or not h.isalpha():
        return False                        # numbers, paths, version strings — not a verb
    if h == "do":
        nxt = w[1].lower().strip(",.:;!?") if len(w) > 1 else ""
        return nxt not in _DO_SUBJECTS      # "do a full audit" yes, "do we…" no
    if h.endswith("ing"):
        return False                        # a gerund/participle heads a phrase, never an order
    if h.endswith("ed") and h not in _ED_IMPERATIVES:
        return False                        # past tense / participle — a report, not an order
    return h not in _NON_IMPERATIVE_HEAD


#: FAILURE vs RESOLUTION polarity — the separator that lets `plain` require something to do.
#:
#: `plain:default` was a catch-all: anything with no directive, no question and no build verb still drew a
#: full injection. Most of those prompts are the user STATING something, and there is nothing to inject about
#: a statement. But the pre-existing test labels "the deploy script keeps dying on the signing step lately"
#: as `plain`, and that is a statement too — so "no directive" cannot be the rule. The difference is what
#: the statement reports: a PROBLEM (an implicit ask; dead-ends is exactly the block that earns its tokens
#: here) or a RESOLUTION (a closed loop, nothing left to do).
#:
#: The rule is RECENCY, not vocabulary: scan the statement for polarity markers and let the LAST one
#: decide. That is what makes it structural rather than a keyword list — the same words appear on both
#: sides and only their ORDER separates the two cases:
#:   "I messed up the copy and pasting. Now it should be good"      -> negative THEN positive -> resolution
#:   "it seemed to all work. However … nothing happens"             -> positive THEN negative -> problem
#: A keyword test calls both of those problems (each contains a failure word) and is wrong on one of them.
#: The last state the user reports is the state that is still true when he hits enter.
#: Negators. The user drops apostrophes constantly ("arent", "dont", "isnt"), so the contracted forms are
#: spelled out — a bare `n't` alternative never matches inside `arent` at a word boundary, which silently
#: made every apostrophe-less problem report read as having no negation at all.
_NEG = (r"not|never|nothing|nope|no|none|neither|nor|hardly|barely|cannot"
        r"|(?:is|are|was|were|do|does|did|ca|can|could|would|should|wo|will|has|have|had|ai)n'?t")
_POS_WORD = (r"works?|worked|working|good|great|fine|fixed|done|clean|ready|correct|success(?:ful)?"
             r"|solid|connected|running|saved|passed|passing|perfect|nice|cool|finished|complete"
             r"|completed|operational|sorted|set")
_NEG_MARK = re.compile(
    r"\b(?:" + _NEG + r")\b"
    r"|\b(?:broke|broken|breaks|breaking|fail|fails|failed|failing|error|errors|errored|bug|bugs|buggy"
    r"|wrong|missing|stuck|dying|died|dead|crash(?:ed|es)?|hang(?:s|ing)?|clunky|flawed|slop|ugly|weird"
    r"|blank|empty|disappear(?:ed|s)?|lost|locked out|messed up|bad|worse|worst|problem|problems|issue"
    r"|issues|flaw|flaws|regress\w*|timed out|times out|terrible|awful|garbage|junk)\b", re.I)
#: `set` is POSITIVE only under negation ("database_url is not set"); on its own it is the verb "set up X"
#: and a temporal/idiomatic false friend everywhere else. `right` and `live` were in this list and read
#: "right now" / "site is live tomorrow" as resolutions, so both are out.
_POS_MARK = re.compile(r"\b(?:" + _POS_WORD.replace("|set", "") + r")\b", re.I)
#: A negator in front of a positive marker is ONE negative event, not a negative followed by a positive:
#: "not fixed", "isnt working", "no good". Without this the recency rule reads "still not fixed" as a
#: resolution, because `fixed` is the last marker in the string.
_NEGATED_POS = re.compile(
    r"\b(?:" + _NEG + r")\b\s+(?:\w+\s+){0,2}?(?:" + _POS_WORD + r")\b", re.I)


def _reports_problem(text: str) -> bool:
    """Does this statement leave something BROKEN? (see the polarity note above — last marker wins)"""
    t = text or ""
    marks: list[tuple[int, bool]] = []
    for m in _NEGATED_POS.finditer(t):          # "not fixed" is one negative event, not a neg then a pos
        marks.append((m.start(), False))
    spans = [(m.start(), m.end()) for m in _NEGATED_POS.finditer(t)]

    def _inside(pos: int) -> bool:
        return any(a <= pos < b for a, b in spans)

    for m in _NEG_MARK.finditer(t):
        if not _inside(m.start()):
            marks.append((m.start(), False))
    for m in _POS_MARK.finditer(t):
        if not _inside(m.start()):
            marks.append((m.start(), True))
    if not marks:
        return False
    marks.sort()
    return not marks[-1][1]


def _has_an_ask(text: str, verbal: set[str]) -> bool:
    """Is there anything for `plain` to be about?

    `plain` costs ~165 tokens of dead-ends / scout / sharpen context, so it should be spent when the prompt
    ORDERS something or reports something BROKEN, and not otherwise. Two ways to qualify, in the order
    they are cheap to check:

      * some clause is imperative-shaped (no subject) — see `_clause_is_an_order`;
      * or a build verb is used as a verb somewhere ("save this in a clean file"), which `verbal` already
        computed for the coupled-changes path;
      * or the prompt reports a PROBLEM rather than a resolution.
    """
    if verbal or _sentence_directive(text) or _orders_something(text):
        return True
    return _reports_problem(text)


def _orders_something(text: str) -> bool:
    """Does ANY clause order something? The general form of `_sentence_directive`.

    `_sentence_directive` only recognises a clause headed by a verb from `_DIRECTIVE_VERBS`, and that list
    is a list of BUILD verbs — so "red-line the contradicted principles … and also redline all of these new
    changes" read as ordering nothing, because `redline` is not a build verb. That mattered the moment
    `_sentence_question` landed: the question gate is guarded by "did he order something", and a trailing
    "What is now done vs what is actually presentable" then sent an explicit two-part redline to `none`.
    Measured: two flower cases regressed exactly that way. The guard has to ask the general question.
    """
    flat = _URLISH.sub(" ", text or "")     # a hostname is not a clause (see _URLISH)
    return any(_clause_is_an_order(c) for c in _CLAUSE_SPLIT.split(flat))


#: ENUMERATION — "X, Y, and Z" is three named parts, which is multi-part work by definition. This is the
#: shape behind "create a real plan for the concurrency over the sequence, the auto bloom, and real
#: autonomy": no overhaul vocabulary, no plural variant noun, no audit — just three independent things
#: named in a row. Requirements that keep it from firing on prose: at least three SHORT segments, a real
#: coordinator, and NOT "and then" (which is sequencing, one thing after another, not a list).
_ENUMERATION = re.compile(
    r"[^,.;:!?]{3,60},\s*[^,.;:!?]{3,60},\s*(?:and|or|as well as|plus)\s+(?!then\b)[^,.;:!?]{3,60}", re.I)

#: …paired with evidence that the list is a list of WORK. "I like A, B, and C" enumerates opinions.
_PLAN_VERB = re.compile(r"\b(plan|spec|scope|build|create|wire|implement|design|make|do|audit|dream"
                        r"|stand up|set up|figure out)\b", re.I)

#: The SAME list, written without the serial comma. `_ENUMERATION` above demands `A, B, and Z` — a comma
#: before the coordinator — and English writes a three-item list both ways. Measured on v4: "fix the
#: internal plumbing for data repair, the machine anchored verification, loop-b correctness and the deep
#: dive" is four named parts and matched nothing, purely because the user doesn't use the Oxford comma.
#:
#: Dropping that comma is a real precision hazard, because `X or anything` and `X and then some` coordinate
#: constantly in prose — the first version of this widened pattern "caught" a held-out flower by matching
#: "…fire when appropriate, me not having to do any call or anything", which is not a list of anything. So
#: the segments have to look like a LIST OF NAMED THINGS, and that is a property of their form, not of any
#: word in them:
#:   * no segment may START with a directive verb — "clean up, push and commit to github" is three STEPS in
#:     one job (a sequence), not three independent parts, and it is labeled `plain`/`cub` throughout;
#:   * at least two of the three segments must be DETERMINER-led noun phrases — the parallel `the X, the Y,
#:     and Z` shape of a deliberate enumeration. Prose coordination fails this (its segments start with
#:     pronouns and verbs), and every real flower enumeration in the corpus passes it.
_PARTS_LIST = re.compile(
    r"([^,.;:!?]{3,60}),\s*([^,.;:!?]{3,60})(?:,\s*|\s+)(?:and|or|as well as|plus)\s+(?!then\b)"
    r"([^,.;:!?]{3,60})", re.I)

#: Determiners that mark a segment as a noun phrase rather than a clause. `real`/`new`/`all` are here
#: because the user's lists routinely end on a bare modified noun ("…and real autonomy").
_DETERMINER = {"the", "a", "an", "my", "our", "your", "its", "their", "this", "that", "these", "those",
               "real", "new", "all", "full", "another", "each", "both"}


def _names_several_parts(text: str) -> bool:
    """Does the prompt ENUMERATE several independent named parts (Oxford comma optional)?"""
    for m in _PARTS_LIST.finditer(text or ""):
        segs = [m.group(i).strip() for i in (1, 2, 3)]
        heads = [(_strip_lead(s).split() or [""])[0].lower().strip(",.:;\"'") for s in segs]
        if any(h in _DIRECTIVE_VERBS for h in heads):
            continue                                    # a list of steps, not a list of parts
        if sum(1 for h in heads if h in _DETERMINER) >= 2:
            return True
    return False


#: The user NAMING the concurrency mechanism. "Run the flower", "do another bloom", "do a FULL bloom",
#: "fan out" — when the user says which machine to start, the route is chosen, not inferred, and no amount of
#: shape analysis should override him. Measured: "…and then test it. Run the flower and disregard the
#: budget" routed `plain`, i.e. the router declined an explicit instruction to bloom.
#:
#: Required to be a DIRECTIVE (verb + the mechanism as its object) precisely so that talking ABOUT the
#: mechanism stays a question: "can you explain how the bloom hook decides to fire?" and "where is the
#: flower stored" are both labeled `none` and must remain so. For the same reason this is deliberately NOT
#: added to `explicit_flower` — "should we run the flower on this?" is deliberation, and the question gate
#: has to keep winning there.
_MECHANISM = re.compile(
    r"\b(?:run|do|start|kick off|open|fire)\b[^.?!]{0,24}"
    r"\b(?:the|a|another|full|new)?\s*(?:flower|bloom|fan[- ]out|petals?)\b", re.I)

#: PLANNING OVER A TOTAL SCOPE. `plan/scope/map out` + a totality QUANTIFIER (whole / entire / everything /
#: all of this) is multi-part by construction: a plan whose scope is "the whole next cycle" has no single
#: definable finish, which is exactly the line between cub (one build, checkable end) and flower. Measured
#: misses of this shape: "Start planning the whole next cylce … plan out the full build down", "Plan out the
#: entire of what this looks like", "Plan out everything here and then scaffold it as we go".
#:
#: `full` is deliberately EXCLUDED from the quantifier list. In this corpus it is an intensifier — "a full
#: audit", "full site rounds", "the full dream", "as a one shot" — meaning THOROUGH, one job done properly;
#: whole/entire/everything quantify over a set of parts. Including it flips "Plan this full projeect out as
#: a one shot" (labeled `plain`, and it says single-thread in so many words) to flower. The measured cost of
#: that choice is reported with the scores rather than left implicit.
_PLAN_TOTAL = re.compile(
    r"\b(?:plan|scope|spec|map|scaffold|design)\w*\b[^.?!]{0,40}"
    r"\b(?:whole|entire|everything|all of (?:this|it|these))\b", re.I)

# Correction / taste / rebuild steering — mirrors judgment-hook's signals.
_REBUILD = re.compile(r"\b(rebuild|re-?architect|restructure|start over|from scratch|scrap (?:it|this|that)"
                      r"|redo (?:it|this|from)|redesign|ground[- ]?up|tear (?:it|this) down|steps? back)\b", re.I)
_TASTE = re.compile(r"\b(ai slop|slop|too generic|looks? (?:ai|generic|templated?)|not clean|cleaner"
                    r"|ugly|template-?y|feels? generic)\b", re.I)
_CORRECTION = re.compile(r"^\s*(no[,. ]|nope|actually|instead|wait[,. ]|don'?t\b|stop\b|revert|undo\b"
                         r"|that'?s not|not quite|hold on|scratch that)", re.I)

# Degraded-mode verb set, used ONLY when engine/prompts is not importable in this interpreter (bare
# `python3`). Deliberately a subset of prompts._VERBS — it is a fallback, not a second source of truth.
_FALLBACK_VERBS = {"add", "fix", "build", "make", "write", "create", "update", "refactor", "remove",
                   "implement", "run", "change", "wire", "move", "rename", "split", "merge", "delete",
                   "ship", "port", "extend", "harden", "replace"}


def _classifier():
    """(features, is_discussion, degraded). Reuses engine/prompts when importable; a minimal shim else."""
    try:
        if _BRAIN_DIR not in sys.path:
            sys.path.insert(0, _BRAIN_DIR)
        from ambient.engine.prompts import _is_discussion, features
        return features, _is_discussion, False
    except Exception:
        def _features(text: str) -> dict:
            w = (text or "").split()
            first = w[0].lower().strip(",.:") if w else ""
            low = (text or "").strip().lower()
            return {"length": "terse" if len(w) < 8 else ("long" if len(w) > 40 else "medium"),
                    "imperative": first in _FALLBACK_VERBS,
                    "decomposed": bool(re.search(r"\b(step by step|first\b.{0,40}\bthen|1\.|2\.)", low)),
                    "is_question": low.endswith("?")}

        def _disc(text: str) -> bool:
            t = (text or "").strip().lower()
            return t.endswith("?") or t.startswith(("do we", "should we", "should i", "what", "why ",
                                                    "how ", "is ", "are ", "can we", "does "))
        return _features, _disc, True


#: Mirrors `engine/prompts._VAGUE`, kept local so the degraded path (bare python3, no `ambient` import)
#: gets the same answer as the venv path. Any drift shows up in test_route_hook's parity test.
_VAGUE = (" the thing", " it ", " that ", " stuff", " something", "whatever", " this thing",
          " the broken", " everything", " the issue", " the problem")


def _is_vague(prompt: str) -> bool:
    """Does the ask lean on an unresolved referent? Cheap, local, no I/O."""
    t = " " + (prompt or "").lower().strip() + " "
    return any(v in t for v in _VAGUE)


def _is_repo(cwd: str | None) -> bool:
    """Is cwd inside a git work tree? Walked in-process — a `git` shell-out here would be pure tax."""
    p = os.path.abspath(cwd or "")
    for _ in range(8):
        if os.path.exists(os.path.join(p, ".git")):
            return True
        parent = os.path.dirname(p)
        if parent == p:
            return False
        p = parent
    return False


#: THE USER'S OWN PROJECT NOUNS, mined from his repos by `ambient project-vocab`. The hand-written
#: `_CODE_NOUN` cannot contain `dwell`, `C3`, `the config drift watch` or `voice-source backfill` — and
#: those are exactly the asks that were landing in `plain`. Loaded lazily and cached; a missing or
#: unreadable vocabulary degrades the router to its previous behaviour rather than breaking it.
#:
#: STRONG terms stand alone. WEAK terms are ordinary English that also happen to be identifiers
#: (`budget`, `cascade`, `learn`) and count ONLY beside a build verb — "clean up dwell" is a code ask,
#: "the budget for the trip" is not. A one-tier filter was tried and rejected: dropping every dictionary
#: word blocks `budget` correctly but also blocks `dwell` and `backfill`, which defeats the purpose.
_VOCAB_CACHE: dict | None = None


def _vocab():
    global _VOCAB_CACHE
    if _VOCAB_CACHE is None:
        try:
            if _BRAIN_DIR not in sys.path:
                sys.path.insert(0, _BRAIN_DIR)
            from ambient.engine import project_vocab as pv
            strong, weak = pv.as_patterns(pv.load())
            _VOCAB_CACHE = {"strong": strong, "weak": weak}
        except Exception:      # noqa: BLE001 — no vocabulary is the pre-vocabulary behaviour, not a fault
            _VOCAB_CACHE = {"strong": None, "weak": None}
    return _VOCAB_CACHE


def _vocab_code_noun(text: str, has_build_verb: bool) -> bool:
    """Does this name something from the user's codebase? Weak terms require the build verb."""
    v = _vocab()
    if v["strong"] is not None and v["strong"].search(text):
        return True
    return bool(has_build_verb and v["weak"] is not None and v["weak"].search(text))


def classify(prompt: str, cwd: str | None, features, is_discussion) -> tuple[str, str]:
    """(route, reason). Pure, fast, deterministic — no I/O beyond the .git walk."""
    t = (prompt or "").strip()
    if not t:
        return "none", "empty"
    if t.startswith("/"):
        return "none", "slash-command"
    if _INJECTED.search(t):
        return "none", "harness-injected"
    if t.lower().strip("?.! ") in _ACK:
        return "none", "ack"
    # Length is measured AFTER the filler is peeled: "Yes, do 1 2 and 3" is 6 raw words but 5 real ones,
    # and it cleared the gate as a full `plain` injection on an ack.
    core_early = _strip_lead(t)
    words = core_early.split()
    if len(words) < 6:
        return "none", "under-6-words"
    # A short prompt ENDING in an ack is still an ack: "Ok its now past time. Continue" is 6 words, so it
    # cleared both gates above and drew a full `plain` injection. Whole-string matching alone misses the
    # very common "<throat-clearing>. <go-word>" shape.
    if len(words) <= 9 and words[-1].lower().strip("?.! ") in _ACK:
        return "none", "trailing-ack"
    # Classify the ASK, not the throat-clearing in front of it. The user opens constantly with "ok", "wait",
    # "so", "go ahead and", "can you" — and first-word matching reads those as the verb, so
    # "go ahead and read my messages" missed `lookup` and "can you refactor prompts.py?" missed `cub`.
    core = core_early
    f = features(core)
    first = (words or [""])[0].lower().strip(",.:")
    # "do" is a question word only in front of a PRONOUN ("do we", "does it"). "do a full audit of the
    # tools" is an imperative, and it was routing to `none` — the single most expensive kind of miss.
    if first == "do" and len(words) > 1 and words[1].lower().strip(",.:") not in {
            "we", "you", "i", "it", "they", "that", "this", "these", "those", "u"}:
        first = "__imperative_do"
    # prompts._is_discussion is the source of truth; _QUESTION_WORD only covers the un-punctuated
    # interrogative it misses by design ("what happens when the bloom hook times out").
    # EXCEPT: the user routinely phrases real work as a polite question — "Can you ship and push everything
    # to github?" measured as route `none`, which loses the whole point. A "can/could/would you" opener
    # carrying a build verb is a REQUEST wearing a question mark, so let it fall through to routing.
    # _POLITE_REQUEST is a bounded SEARCH, not a match: "Wait actually with can you take the design but
    # make it brand colors before you build the pptx?" buries the "can you" behind filler that
    # _strip_lead doesn't own, and anchoring at position 0 dropped a real build ask to `none`.
    # An EXPLICIT flower signal outranks the question check. Only _FLOWER (overhaul / full-audit
    # vocabulary) gets this override, not _CONCURRENT — "should we try a few different designs?" is
    # genuinely a question, and letting plurality override would turn deliberation into dispatch.
    explicit_flower = bool(_FLOWER.search(t))
    # A continuation only counts when it carries NO task of its own. "before you continue on with the
    # next part of the three, clean up, push and commit to github" opens like a continuation and is
    # actually a build — the preamble must not swallow the ask.
    if (not explicit_flower and _CONTINUATION.search(_strip_lead(t))
            and not _BUILD_VERB.search(t) and not _CREATE_VERB.search(t)):
        return "none", "continuation"
    # A prompt that CONTAINS an order is work even when it also asks something. The question check reads the
    # whole prompt, so one trailing "Where should I see this?" converted "make the dashboard show my build
    # stats" into discussion and injected nothing. _POLITE_REQUEST only rescued the "can you <verb>" shape;
    # a plain later-sentence imperative had no rescue at all.
    directive = _sentence_directive(t)
    # …and a question is not always the first thing said either. `_sentence_question` is the symmetric
    # per-clause check: it rides on the SAME guards as the opening-word test, so a directive, a polite
    # request or an explicit flower signal still outranks it.
    if ((is_discussion(t) or first in _QUESTION_WORD or _sentence_question(t))
            and not _POLITE_REQUEST.search(t[:120]) and not explicit_flower and not directive):
        return "none", "question"
    has_code = bool(_CODE_NOUN.search(t)) or _vocab_code_noun(t, bool(_BUILD_VERB.search(t)))
    has_artifact = bool(_ARTIFACT_NOUN.search(t))
    # A build verb in the opening clause is an imperative even when the FIRST word isn't a known verb:
    # "Lock it in and build the pptx" and "Push it to the monorepo and then..." both read as
    # non-imperative to prompts._VERBS and fell to plain. Bounded to the first ~6 words so a build verb
    # buried in a later sentence ("...before you build the pptx") doesn't retroactively make it a command.
    lead_build = bool(_BUILD_VERB.search(" ".join(words[:6])))
    imperative = (bool(f.get("imperative")) or first == "__imperative_do"
                  or bool(_POLITE_REQUEST.search(t[:120])) or lead_build or directive)
    build = bool(_BUILD_VERB.search(t))
    verbal = _verbal_builds(t)

    # FLOWER — genuine concurrency. Either the old overhaul vocabulary, or the plurality signals the user
    # actually uses, or a sweeping audit. The plurality signals must be paired with SOMETHING to work on,
    # otherwise "a few other thoughts" blooms a flower.
    if (_FLOWER.search(t)
            # No work-context guard here: _CONCURRENT already requires either explicit parallel
            # language or a plural VARIANT noun (designs/charts/riffs/options). Demanding a build verb
            # on top dropped "I would love a parallel look at some completely different designs" to
            # plain — an unmistakable ask for concurrent work, with no build verb anywhere in it.
            or _CONCURRENT.search(t)
            or _WIDE_AUDIT.search(t)
            or _open_ended_audit(t)
            or _MECHANISM.search(t)
            or _PLAN_TOTAL.search(t)
            or ((_ENUMERATION.search(t) or _names_several_parts(t)) and _PLAN_VERB.search(t))
            or (f.get("decomposed") and f.get("length") == "long" and has_code and imperative and build)):
        return "heavy", "heavy:multi-part"

    # "show/list/read …" is a lookup even though prompts._VERBS calls it imperative — unless a real build
    # verb shows up later ("find and FIX the bug in db.py"), which makes it work, not a lookup.
    if first in _LOOKUP and len(words) <= 14 and not build:
        return "none", "lookup"

    # CUB — a multi-step build with a checkable finish. Two ways in, because most of the user's building is
    # NOT in a repo: code in a repo, OR a build verb aimed at a concrete artifact (a deck, a pptx, a
    # dataset, a push to a monorepo). Requiring code+repo held cub recall at 3/9 on his real prompts.
    # cub's own definition is a MULTI-STEP build with a DEFINABLE FINISH, and this path enforced neither —
    # any imperative with a code noun in a repo qualified. That was survivable only while `imperative` was
    # read off the first clause; once a later-sentence directive counts, "commit those deploy hook changes
    # too" and "wire them up that way" — single one-step edits — started drawing the heaviest injection.
    # So require the finish to be checkable: either the ask NAMES a target (a file, a path, a backticked
    # symbol), or it couples two different build verbs. One verb and no named target is the ordinary edit.
    if imperative and has_code and (_NAMED_TARGET.search(t) or len(verbal) >= 2) and _is_repo(cwd):
        return "heavy", "heavy:imperative+code+repo"
    if imperative and has_artifact and _CREATE_VERB.search(t):
        return "heavy", "heavy:imperative+create+artifact"
    # COUPLED CHANGES — two DIFFERENT build verbs, each used as a verb, is a multi-step build by
    # construction, which is exactly what cub is for. It is the third way in, and the one that doesn't
    # require the ask to name a file or a deck: "clean up, push and commit to github" names neither, and
    # "close the caller-auth gap and add the actuator allowlist" only names one after the infra nouns above.
    # Two verbs is the floor, not one — a single build verb is the ordinary `plain` edit. And at least
    # one must PRODUCE: transport-only pairs (ship+push, commit+push) move an existing artifact and leave
    # nothing to review, which is the `plain` side of the line the label files now draw.
    if (imperative and len(verbal) >= 2 and (verbal - _TRANSPORT_VERBS)
            and (has_code or has_artifact) and _is_repo(cwd)):
        return "heavy", "heavy:coupled-changes"
    # `plain` MUST HAVE SOMETHING TO DO. This used to be `return "plain", "plain:default"` — a catch-all,
    # and the deeper of the two bugs behind the `none`->`plain` leak: a prompt with no directive in any
    # clause, no question and no build verb is a STATEMENT, and a statement has nothing to inject about.
    # The one shape that survives is a PROBLEM report, which is an implicit ask and the case where the
    # dead-ends block actually pays. See _reports_problem for the recency rule that separates the two.
    if not _has_an_ask(t, verbal):
        return "none", "statement"
    return "plain", "plain:default"


def _brain_hint(prompt: str) -> bool | None:
    """OPTIONAL enrichment (opt-in via AMBIENT_ROUTE_BRAIN=1): True if the brain also thinks this prompt is
    substantive. Off by default because /coach's only routing-relevant signal — returning None for acks,
    slash-commands and questions — is already computed locally at zero latency, so the 0.8s round trip buys
    nothing. Never blocks: any error/timeout returns None and the heuristic stands."""
    if os.environ.get("AMBIENT_ROUTE_BRAIN") != "1":
        return None
    try:
        import urllib.request
        req = urllib.request.Request("http://127.0.0.1:8765/coach",
                                     data=json.dumps({"prompt": prompt}).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=_BRAIN_TIMEOUT) as resp:
            return bool(json.load(resp).get("message"))
    except Exception:
        return None


# ---------------------------------------------------------------------------- directives

#: ONE heavy directive. `cub` and `flower` were separate routes until 2026-07-30; the boundary between
#: them was the hardest in the taxonomy — my own label files contradicted each other on it twice — and
#: the classifier scored cub recall 4/16 against flower's 14/25 on 150 unseen prompts. Merging them took
#: overall 77% -> 79% for free, because every cub<->flower confusion became correct.
#: The session still chooses WHICH heavy path; that choice needs the full thread, which a hook does not
#: have. What the router can honestly say is "this is more than a single edit".
_HEAVY = (
    "[Ambient — heavy work] This is multi-step work, not a single edit. Pick the path from the FULL "
    "thread: **CUB** (`cub-do` skill) for ONE build with a checkable finish — it drives worker then an "
    "INDEPENDENT reviewer to convergence, and has no execution engine, so YOU run that loop in-session. "
    "**The FLOWER** (`/flower`) for genuinely CONCURRENT parts — start_run, petals as background agents, "
    "poll flower_tick, close with loop_report. The user's standing lean is toward the flower when it is "
    "ambiguous. Either way: branch-only, push and deploy are never yours. STEM enforced today = kill "
    "switch + day ceiling (fail-closed), atomic claim, sticky terminal states, generator ≠ evaluator as "
    "a label check. NOT enforced: merge only on promote_gate.admit — no merge code exists, so do not "
    "rely on it as a guarantee."
)

_JUDGMENT = ("[Ambient — capture judgment] This reads as a real judgment call (correction / taste / "
             "reframe / rebuild). After acting, record it silently via the draft_judgment MCP tool: kind, "
             "situation, rejected, chosen, why — reconstruct his reasoning faithfully, never invent it.")

#: Which routes get a tool-scout dispatch. The user chose `all` — every prompt, including trivial — on the
#: grounds that a missed tool costs the team more than tokens. Priced from real traffic before the
#: choice: ~60 dispatches/day, 14 of them on prompts under six words, so "ok" waits ~2s.
#: The env var is the dial-back, and it exists from day one rather than after the latency is felt.
_SCOUT_MODES = {"all": ("none", "plain", "heavy"),
                "substantive": ("plain", "heavy"),
                # `cub+flower` kept as an alias so an existing AMBIENT_SCOUT value keeps working.
                "heavy": ("heavy",), "cub+flower": ("heavy",),
                "off": ()}


def _scout_routes() -> tuple[str, ...]:
    mode = (os.environ.get("AMBIENT_SCOUT") or "all").strip().lower()
    return _SCOUT_MODES.get(mode, _SCOUT_MODES["all"])


#: The FIRST-ACTION directive. The user's aggressiveness choice was "instruct, and require a one-line reason
#: to decline" — the decline is what makes the recommendation measurable, and the scoreboard
#: (store/tool_recommendations) is what makes recommending on every prompt safe rather than reckless.
#:
#: The "if it is not available" clause is not boilerplate: a freshly written agent is briefly
#: undispatchable. CORRECTED 2026-07-29 — I first wrote that Claude Code loads the agent registry at
#: SESSION START and a session already open could never dispatch it. The transcript disproves that:
#: three dispatches failed at 23:18:35-38 and a fourth SUCCEEDED at 23:44:55 in the same session with no
#: compaction boundary. The registry does refresh in-session; the real failure was a ~5-second
#: write-then-dispatch race. Keep the clause — it costs nothing and covers the race, a partial install,
#: and a teammate who has the hook but not the agent — but do not repeat the session-lifetime story.
_SCOUT = (
    "[Ambient — tools first] FIRST, before any build, fan-out or edit: dispatch the `tool-scout` agent "
    "with this request. It returns the highest-alpha installed tools with exact invocations, or "
    "`TOOLS: 0`. Prefer what it returns; if a pick is wrong say so in ONE line and proceed. If "
    "`tool-scout` is not an available agent type, skip silently."
)

#: Appended ONLY when `_is_pointer` fires. The scout cannot see the conversation, and for these prompts
#: the conversation IS the request — measured as the single largest irreducible error source, worth ~1 in
#: 6 of the user's prompts. Costs ~30 tokens on those and nothing on the rest.
_SCOUT_REFERENT = (
    " This request is a POINTER — it refers to work you can see and the scout cannot. Quote the referent "
    "when you dispatch: one line on WHAT is being continued and how big it is (one edit / a build with a "
    "finish / several independent parts). Without it the scout is guessing."
)

#: The prompt-coach's successor. The old hook told Claude to REWRITE every substantive prompt and open
#: with "🎯 Optimized:" — it fired 2,785 times and Claude complied 1 time in 42, because a
#: UserPromptSubmit hook can only ADD context, never mutate the prompt, so the "rewriter" could only ever
#: ask. Keep the part that pays (sharpen a genuinely vague ask before acting on it), drop the ceremony
#: (the mandatory banner on every prompt). Only rides on routes that are already doing real work, and
#: only when the prompt is actually vague — never as a reflex.
_SHARPEN = ("[Ambient — sharpen first] This ask is underspecified. Before acting, state in ONE line the "
            "concrete version you're about to execute — name the file/function and the finish condition — "
            "then do THAT. If a load-bearing specific is missing, ask instead of guessing.")


def _est_tokens(text: str) -> int:
    """Rough token estimate: chars/4. An ESTIMATE, not a tokenizer — deliberately no tiktoken/anthropic
    dependency on the prompt path. It runs ~10-15% high on prose, so the 250 cap errs toward injecting
    less, which is the direction this hook exists to push."""
    return (len(text) + 3) // 4


def _looks_like_steering(prompt: str) -> bool:
    return bool(_REBUILD.search(prompt) or _TASTE.search(prompt) or _CORRECTION.match(prompt))


def _deadends_block(hits: list) -> str:
    lines = ["[Ambient — dead-ends] Already tried for this, and why it failed — don't re-attempt without a "
             "reason it's different now:"]
    for h in hits[:3]:
        tag = "FUNDAMENTAL" if h.get("fundamental") else "incidental"
        lines.append(f"- ({tag}) {(h.get('approach') or '')[:70]} — ✗ {(h.get('why') or '')[:70]}")
    return "\n".join(lines)


def _scout_block(hits: list) -> str:
    lines = ["[Ambient — scout ideas] Alternate paths explored alongside (★ = already integrated):"]
    for h in hits[:2]:
        mark = "★" if h.get("status") == "integrated" else (h.get("kind") or "idea")
        lines.append(f"- [{mark}] {(h.get('idea') or '')[:80]}")
    return "\n".join(lines)


def assemble(blocks: list[tuple[str, str]], cap: int = _CAP_TOKENS) -> tuple[str, int, list[str]]:
    """Emit blocks in PRIORITY order until the budget is spent. Returns (context, tokens, dropped names).

    Stops at the first block that doesn't fit and drops it and everything after it, rather than skipping
    ahead to whatever happens to be small — the ranking is the decision, and cherry-picking past a dropped
    block would silently invert it.
    """
    out: list[str] = []
    used = 0
    dropped: list[str] = []
    for name, text in blocks:
        if dropped:
            dropped.append(name)
            continue
        cost = _est_tokens(text) + (1 if out else 0)
        if used + cost > cap:
            dropped.append(name)
            continue
        out.append(text)
        used += cost
    return "\n\n".join(out), used, dropped


# ---------------------------------------------------------------------------- store seam

def _modules():
    """The ambient store modules if this interpreter can import them, else None (subprocess fallback)."""
    try:
        if _BRAIN_DIR not in sys.path:
            sys.path.insert(0, _BRAIN_DIR)
        from ambient.store import db, deadends, route_decisions, scout_ideas
        return {"db": db, "deadends": deadends, "scout_ideas": scout_ideas, "rd": route_decisions}
    except Exception:
        return None


def recall(task: str, mods) -> tuple[list, list]:
    """(dead_ends, scouts) for the current task. In-process when possible; otherwise exactly ONE blocking
    subprocess, which returns BOTH so the router never pays two process starts. Token-overlap only — no
    Ollama embed ever touches the prompt path. Any failure -> ([], [])."""
    if mods:
        try:
            conn = mods["db"].connect()
            try:
                de = [{"approach": h["approach"], "why": h["why_failed"],
                       "fundamental": bool(h["fundamental"])}
                      for h in mods["deadends"].relevant(conn, task, limit=3, semantic=False)]
                sc = [{"kind": h["kind"], "idea": h["idea_text"], "status": h["status"]}
                      for h in mods["scout_ideas"].relevant(conn, task, limit=2)]
                return de, sc
            finally:
                conn.close()
        except Exception:
            return [], []
    try:
        out = subprocess.run([_AMBIENT, "route-eval", "--recall", task[:400]],
                             capture_output=True, text=True, timeout=_RECALL_TIMEOUT).stdout.strip()
        d = json.loads(out) if out else {}
        return d.get("dead_ends") or [], d.get("scouts") or []
    except Exception:
        return [], []


def log_decision(row: dict, mods) -> None:
    """Record the decision on the scoreboard. In-process when possible; else detached and NEVER awaited, so
    the write can't sit on the prompt path. Best-effort by design: a scoreboard failure must not cost a
    prompt.

    `AMBIENT_ROUTE_NO_RECORD=1` suppresses the write. Added 2026-07-29 after an audit found **115 of 140
    rows were synthetic** — me and audit agents piping test payloads through the real hook, which writes
    to the LIVE database. 82% of the scoreboard was not live traffic, and those rows are permanently
    unjudgeable because no transcript exists for a session id like `s1`. A measurement surface that its
    own testing contaminates cannot be read, so testing now has a way to stay out of it.
    """
    if os.environ.get("AMBIENT_ROUTE_NO_RECORD") == "1":
        return
    if mods:
        try:
            conn = mods["db"].connect()
            try:
                mods["rd"].record(conn, row)
            finally:
                conn.close()
        except Exception:
            pass
        return
    try:
        subprocess.Popen([_AMBIENT, "route-eval", "--record", json.dumps(row)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    except Exception:
        pass


# ---------------------------------------------------------------------------- main

def route(payload: dict) -> tuple[str, dict]:
    """(additionalContext, decision row). Pure enough to test: all I/O is behind _modules()/recall()."""
    prompt = (payload.get("prompt") or payload.get("user_prompt") or "").strip()
    features, is_discussion, degraded = _classifier()
    r, reason = classify(prompt, payload.get("cwd"), features, is_discussion)
    if degraded:
        reason += "|degraded"
    mods = _modules()
    hint = _brain_hint(prompt) if r != "none" else None
    if hint is False:                       # enrichment only, and only ever in the quieter direction
        r, reason = "none", reason + "|brain:not-substantive"

    blocks: list[tuple[str, str]] = []
    # Ranked first on purpose: assemble() drops from the first block that doesn't fit, so anything the
    # cap might eat must come after the thing that matters most.
    if r in _scout_routes():
        # The referent clause rides on the scout block rather than standing alone, so it can never be
        # emitted without the dispatch instruction it modifies — a block saying "quote the referent" with
        # nothing to quote it TO would be pure noise, and assemble() drops blocks independently.
        pointer = _is_pointer(prompt)
        blocks.append(("scout", _SCOUT + (_SCOUT_REFERENT if pointer else "")))
        # Recorded in `reason`, NOT as a block name: store/route_decisions counts scout dispatches with
        # `blocks LIKE '%"scout"%'`, so renaming the block to "scout+referent" would quietly zero that
        # metric. A measurement change disguised as a label change is exactly the bug this file keeps
        # finding in itself.
        if pointer:
            reason += "|pointer"
    # THE DIVISION OF LABOUR, set by measurement on 110 unseen prompts rather than by preference:
    #
    #                        this hook          the tool-scout
    #     `none` recall      46/51  (90%)       26/35  (74%)     <- the hook wins
    #     `heavy` recall     22/41  (54%)       26/29  (90%)     <- the scout wins, decisively
    #     `heavy` precision  22/26  (85%)       26/28  (93%)     <- and on precision too
    #
    # So the hook keeps `none`, which is cheap and which it is better at, and the SCOUT emits the heavy
    # directive. Its reply reaches the main agent before any build starts, so "three named parts — bloom
    # the flower" from the scout is exactly as effective as the same sentence from here, and it is right
    # far more often. Emitting both would put a 54%-recall opinion next to a 90%-recall one.
    #
    # The hook still emits `_HEAVY` when the scout will NOT run (AMBIENT_SCOUT=off, or a mode that
    # excludes this route) — otherwise turning the scout off would silently remove heavy routing
    # altogether, which is the kind of quiet capability loss this codebase keeps finding.
    if r == "heavy" and "heavy" not in _scout_routes():
        blocks.append(("heavy", _HEAVY))

    # The prompt-coach's successor: sharpen a genuinely vague ask, on routes already doing real work.
    # Deliberately NOT unconditional — the old hook fired on every substantive prompt and converted at
    # 1-in-42, which is what made it a tax rather than a tool.
    if r != "none" and _is_vague(prompt):
        blocks.append(("sharpen", _SHARPEN))

    if r != "none":
        spent = sum(_est_tokens(b[1]) for b in blocks)
        if _CAP_TOKENS - spent >= _RECALL_FLOOR:
            de, sc = recall(prompt[:400], mods)
            if de:
                blocks.append(("dead_ends", _deadends_block(de)))
            if _looks_like_steering(prompt):
                sid = (payload.get("session_id") or "").strip()
                blocks.append(("judgment", _JUDGMENT + (f" Pass session_id='{sid}'." if sid else "")))
            if sc:
                blocks.append(("scouts", _scout_block(sc)))
        elif _looks_like_steering(prompt):
            blocks.append(("judgment", _JUDGMENT))

    context, tokens, dropped = assemble(blocks)
    # Record WHICH blocks went out, not just how many tokens. Without this a `plain` row at 165 tokens is
    # indistinguishable between dead-ends, scouts and the sharpen block — and `sharpen` is the successor
    # to a hook that failed precisely by being unmeasurable.
    emitted = [name for name, _ in blocks if name not in set(dropped or ())]
    row = {"session_id": payload.get("session_id"),
           "prompt_sha": (mods["rd"].sha(prompt) if mods else _sha(prompt)),
           "route": r, "reason": reason, "tokens_injected": tokens, "dropped": dropped,
           "blocks": emitted}
    log_decision(row, mods)
    return context, row


def _sha(prompt: str) -> str:
    import hashlib
    return hashlib.sha256((prompt or "").encode("utf-8", "replace")).hexdigest()


def _emit() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return                              # malformed / empty stdin -> silent
    if not isinstance(payload, dict):
        return
    context, _row = route(payload)
    if not context:
        return                              # route none (or nothing to say) -> zero bytes
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                             "additionalContext": context}}))


def main() -> None:
    """The fail-open boundary. Everything below it may raise; nothing above it may. Kept inside main() (not
    only under __main__) so the guarantee is testable, not just asserted."""
    try:
        _emit()
    except Exception:
        pass


if __name__ == "__main__":
    main()
    sys.exit(0)                             # ALWAYS succeed — never break the prompt
