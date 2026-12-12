# Triple Coupling: Ambient × Hermes Agent × Claude Code

*Architecture brainstorm — 2026-07-08*

---

## Executive Summary

Ambient's data-collection layer is mature and running (Swift capture agent, 24 trigger types, MCP server, SQLCipher store, Ollama embeddings). The gap isn't "the model needs training" — it's that **everything is propose-only**. The twin persona (`engine/twin.py`) is a context assembly for Claude, not a fine-tuned weight. Catches fire and sit. The Corner nudges Claude Code but has no delivery mechanism beyond `systemMessage`.

Hermes solves the exact gap Ambient has: it's an always-on orchestrator with cron scheduling, memory, skills, kanban dispatch, gateway delivery (Telegram/Discord/etc.), and cheap-model routing. Claude Code is the hand — the thing that actually executes when a catch says "do this."

The three systems compound as: **Ambient perceives and proposes → Hermes orchestrates and delivers → Claude Code executes.**

---

## Diagnosis: What's Alive vs. Dormant

### Alive and working
- `agent/` — Swift capture: keystrokes, screen OCR (Vision), NSWorkspace focus/dwell, idle, calendar. All live.
- `brain/ambient/ingest/` — tailer, rotation, redaction, dedup. Clean.
- `brain/ambient/store/` — SQLite + sqlite-vec + SQLCipher. Events, entities, enrichments, catches, code_sessions, code_prompts, mcp_audit.
- `brain/ambient/llm/` — Ollama client (available()), twin_client (MLX LoRA wrapper). Both fail-safe.
- `brain/ambient/mcp/server.py` — FastMCP, ~634 lines, read-only window into Claude.
- `brain/ambient/engine/triggers.py` — **914 lines, 24 trigger types** (meeting_reentry, entity_reentry, routine, dropped_thread, briefing, evening, meeting_prep, owed_followup, cold_entity, zombie_deal, weekly_review, affinity_draft, workflow_offer, code_stuck, code_resume, ship_log, prompt_review, project_digest, person_followup, person_drift, decision_prompt, decision_review, calibration_scorecard, owed_reply). All wired, all working, all produce catches that just... sit.
- `brain/ambient/engine/learn.py` — outcomes feedback loop, sensitivity tuning per trigger. Working.
- `brain/ambient/engine/autonomy.py` — graduated trust ladder. Never writes external.
- `brain/ambient/engine/twin.py` + `twineval.py` — persona composition + eval harness. Not a trained model; context assembly.
- `brain/ambient/corner/` — live coaching hooks for Claude Code (verify-before-commit, subagent-fan-out).
- `brain/ambient/enrich/claude_code.py` — parses Claude Code transcripts, scores prompt quality.
- `brain/ambient/surface/api.py` — FastAPI on :8765, serves catches to the Swift menubar.
- `train/` — MLX LoRA pipeline. Proof-of-pipeline, not a useful adapter yet.

### Dormant / underutilized
- **The catches themselves** — 24 trigger types producing proposals with no execution path.
- **The twin LoRA** — MLX adapter exists but quality scales with corpus size and is currently "low-hundreds of labeled sessions." The eval gate (`PROMOTE_THRESHOLD = 0.55`) may not be cleared.
- **`engine/workflows.py`** — `repeated_actions()` detects patterns but only proposes templating. No hook into anything that would act on the pattern.
- **`corner/live.py`** — live coaching nudges only surface as systemMessages inside Claude Code sessions. Zero external delivery.
- **The autonomy ladder** — rung 0 (propose-only) is the default. Higher rungs are designed but the system has no external write surface, so even if promoted, there's nothing to act ON externally.
- **Training LoRA** — the corpus exists, the MLX pipeline exists, but the twin is fundamentally a "data + retrieval" play, not a weights play. The README already concluded this: "data + retrieval > the weak fine-tune."

### The core diagnostic insight
Ambient's architecture already made the right pivot: it's not trying to train a model to BE the user. It's trying to become a context engine that makes Claude act AS the user. The problem is purely that there's no delivery + execution layer. Hermes IS that layer.

---

## Coupling Proposals

### 1. Ambient Catch → Hermes Kanban → Claude Code Execution

**Mechanism:** When `brain/ambient/engine/triggers.py` fires a catch with an actionable payload (e.g., `owed_followup` = "you haven't replied to Sarah's email from 3 days ago", `affinity_draft` = "you might want to follow up with Founder X"), a small shim POSTs that catch to Hermes via the kanban API or a webhook endpoint. Hermes creates a kanban task. The Hermes dispatcher spawns Claude Code to execute it.

**What it enables:** The twin goes from "you should reply to Sarah" to actually drafting the reply. `affinity_draft` catches become real draft emails. `code_resume` catches spawn Claude Code sessions to continue abandoned work. `decision_prompt` catches pre-brief you before decisions.

**Why Hermes specifically:** Hermes has `kanban` toolset designed for dispatcher → worker patterns. Hermes knows how to spawn Claude Code (`claude -p`). Hermes can hold the execution context across retries. Ambient has no execution layer and no retry semantics.

**Effort:** 1-2 days. Write a `dispatch.py` in `brain/ambient/engine/` that POSTs actionable catches to Hermes webhook or kanban. Configure Hermes kanban task template that includes the Ambient MCP tools (so Claude Code can pull additional context).

**Priority: P0** — This is the single highest-leverage coupling. It turns Ambient from a notification system into a task-execution system.

---

### 2. Hermes Cron + Ambient MCP = Scheduled Reflections & Briefings

**Mechanism:** Hermes runs a cron job (`cronjob` tool, schedule `0 7 * * *`) that reads the Ambient MCP server (ambient context engine tools: `get_focus`, `get_context`, `get_meeting_prep`, etc.) and synthesizes a daily briefing. Hermes `memory` tool stores what's been briefed before (dedup across days). Delivery via Hermes gateway to Telegram.

**What it enables:** You wake up to a Telegram message: "3 things from yesterday you left open. Sarah's follow-up is 2 days stale. Meeting with X at 2pm — last time you discussed Y. You spent 4h in code yesterday, mostly on cub." Ambient supplies the raw signal; Hermes schedules, deduplicates, composes, and delivers.

**Why Hermes specifically:** Hermes cron is durable (survives restarts), delivery-aware (Telegram/Discord/etc.), and has memory (won't re-brief you on the same thing). Ambient has no cron, no delivery, no cross-session memory.

**Effort:** 4-6 hours. One cron job config, one prompt that reads Ambient MCP and composes the briefing, delivery to your preferred channel.

**Priority: P0** — weekend demo. This is the first thing you can stand up and start using tomorrow morning.

---

### 3. Ambient Workflow Detection → Hermes Skill Auto-Generation

**Mechanism:** `engine/workflows.py:repeated_actions()` already detects repeated actions. Extend it to emit structured "pattern detected" events. Hermes watches for these (via Ambient MCP or webhook) and calls `skill_manage` to create a procedural skill encoding the pattern. The Curator then maintains the skill lifecycle.

**What it enables:** You notice you keep doing [open PR → read diff → run tests → fix linter → push]. Ambient detects the pattern. Hermes creates a skill "PR-review-and-fix" that encodes the steps. Next time Claude Code hits a similar situation, the skill loads and the process is faster. The twin becomes procedural memory, not just episodic.

**Why Hermes specifically:** Hermes skills are the procedural memory layer. They auto-improve through use, the Curator prunes stale ones, and they persist across sessions. Ambient has no equivalent — it can detect patterns but can't encode them into reusable procedures.

**Effort:** 1 day. Extend `workflows.py` to emit richer pattern descriptors. Write a Hermes webhook handler or cron job that reads patterns and calls `skill_manage(action='create')`.

**Priority: P1** — powerful but requires enough repetitive pattern data to be useful. Best after proposals 1 and 2 are running.

---

### 4. Hermes session_search + Ambient Semantic Search = Unified Context Query

**Mechanism:** Register Ambient's MCP server with Hermes (`hermes mcp add ambient -- python -m ambient.mcp.server`). Hermes gains Ambient's semantic tools (entity search, activity timeline, meeting history, code session recall). When you ask Hermes "what was I working on last week?" it queries both its own `session_search` AND Ambient's MCP tools. Two retrieval surfaces, one question.

**What it enables:** Hermes session_search gives you "what did I say to Hermes?" Ambient MCP gives you "what was I doing?" Together: "Last Thursday you asked me about X while working on cub in VS Code, and you had a meeting with Y right after." Full reconstruction.

**Why Hermes specifically:** Hermes already has MCP client support (`hermes mcp add`). Ambient already has FastMCP server. The integration is literally one command + ensuring the Ambient brain is running when Hermes queries it. No new code needed for basic coupling.

**Effort:** 2 hours. `hermes mcp add ambient -- python -m ambient.mcp.server`. Verify connection. Maybe add a Hermes skill that explicitly tells the agent when to consult Ambient MCP vs session_search.

**Priority: P0** — zero-code coupling. Literally one command. Do this first.

---

### 5. Ambient Surfacing API (:8765) → Hermes Webhook = Push-Based Catches

**Mechanism:** Instead of Hermes polling Ambient, Ambient pushes catches to Hermes as they fire. Add a webhook POST to `brain/ambient/surface/api.py` that fires when a new catch is created. Hermes `webhook subscribe` registers a route. The webhook payload includes the catch metadata (trigger type, headline, entity, suggested action). Hermes routes to the appropriate handler: kanban for actionable catches, gateway for informational ones, memory for identity-relevant ones.

**What it enables:** Real-time catch delivery. The moment Ambient detects you've been away from a coding task for 2 hours and detects a `code_resume` trigger, Hermes gets the push and pings you on Telegram: "You were deep in cub auth module for 45 min. Want me to continue that?" Ambient is the trigger; Hermes is the delivery; Claude Code is the executor when you say "yes."

**Why Hermes specifically:** Hermes webhooks are designed for exactly this — external systems pushing events into the agent. Hermes can route a webhook payload to kanban, gateway, memory, or skill creation based on the catch type. Ambient has no routing, no delivery, no multi-surface output.

**Effort:** 1 day. Add webhook POST to catch creation in `triggers.py`. Configure `hermes webhook subscribe ambient-catches`. Write a routing rule (which catch types go where).

**Priority: P1** — more real-time than proposal 2's scheduled briefings, but the scheduled approach is easier to start with.

---

### 6. Hermes Memory as the Twin's Identity Layer

**Mechanism:** Ambient captures everything-you-do as episodic memory (what happened, when, where). Hermes `memory` stores identity-level facts (how the user thinks, what he prefers, what he values, recurring corrections, lessons learned). Link them: Ambient's `compose_persona()` should also pull from Hermes memory when assembling the twin bundle. Hermes memory entries that are behaviorally relevant (coding preferences, communication style, decision heuristics) get indexed by Ambient's embedding system for temporal re-ranking.

**What it enables:** The twin doesn't just know "the user was in VS Code working on cub" (Ambient). It knows "the user prefers prose over bullets, pushes back when framing is off, verifies structurally before trusting" (Hermes memory). Combined: the user asks the twin to draft something, and it sounds like the user because it has both the episodic context AND the identity layer.

**Why Hermes specifically:** Hermes memory is the identity persistence layer. It's curated, cross-session, prioritized (user preferences > environment facts > procedures). Ambient has no equivalent — it captures behavior but doesn't distill it into identity-level patterns.

**Effort:** 1 day. Modify `engine/twin.py:compose_persona()` to also query Hermes memory API or the local `state.db` directly. Add Hermes memory sync to Ambient's enrichment pipeline.

**Priority: P1** — meaningful improvement to twin quality, but requires the other couplings to be in place first.

---

### 7. The Corner → Hermes Delivery (Beyond systemMessage)

**Mechanism:** The Corner (`corner/live.py`) currently surfaces coaching nudges as Claude Code `systemMessage` only. Extend it to also publish to Hermes: a `corner_nudge` webhook POST that Hermes receives and routes to the menubar + Telegram + ambient log. Same nudge, three surfaces. The "verify-before-commit" nudge appears in Claude Code AND pings your phone.

**What it enables:** Coaching at the teachable moment, but not trapped inside the Claude Code TUI. If you're not looking at the terminal, Hermes delivers to Telegram. If you're in flow, systemMessage is enough. Same signal, adaptive delivery.

**Why Hermes specifically:** Hermes gateway multi-surfaces the message. The Corner is a detection engine; Hermes is a delivery engine. Separation of concerns.

**Effort:** 4 hours. Add webhook POST to `corner/live.py`'s `advance()` function. Register Hermes webhook. That's it.

**Priority: P2** — nice-to-have polish. Most impactful when you're actually in heavy Claude Code sessions.

---

### 8. Ollama Embeddings Re-Rank Hermes Memory by Temporal Context

**Mechanism:** Ambient's sqlite-vec stores embeddings of everything-captured. Hermes memory entries are short text. Add a Hermes cron job that periodically exports memory entries, re-embeds them via Ambient's Ollama pipeline, and stores them in Ambient's vector index with temporal metadata. When querying Hermes memory for context, Ambient's embedding index can surface stale memories that are suddenly relevant again based on current activity.

**What it enables:** "Resurrecting memories." You haven't thought about a lesson from 6 months ago, but today's work activates the same embedding neighborhood. Ambient surfaces it: "You learned this before — 'never invent composite indexes' from 2024-11." (That's already in your memory! But what about the one you forgot?)

**Why Hermes specifically:** Hermes memory is the source; Ambient's embedding index is the retrieval layer. Hermes has the cron to periodically sync; Ambient has the vectors to re-surface.

**Effort:** 1 day. Cron job exports Hermes memory to Ambient. Custom Ambient MCP tool for "memory resurrection" queries.

**Priority: P2** — elegant but requires significant corpus to be valuable.

---

## Recommended P0 Implementation Path (Weekend Demo)

**Saturday morning (2 hours):**
1. `hermes mcp add ambient -- python -m ambient.mcp.server` — register Ambient as an MCP server
2. Test it: ask Hermes "what was I working on?" and verify it pulls Ambient context
3. Set up a Hermes cron job for daily briefing at 7am, reading Ambient MCP, delivering to Telegram

**Saturday afternoon (4 hours):**
4. Write `brain/ambient/dispatch.py` — a small module that, when a catch fires with action payload, POSTs to Hermes kanban or webhook
5. Hook it into `engine/triggers.py` for the 5 most actionable trigger types: `owed_followup`, `affinity_draft`, `code_resume`, `dropped_thread`, `decision_prompt`
6. Configure Hermes kanban to auto-dispatch these to Claude Code

**Sunday (4 hours):**
7. Test the full loop: Ambient fires catch → Hermes receives → cron or kanban routes → Claude Code gets dispatched with ambient context → result delivered to Telegram
8. Verify the 3-surface nudge (menubar + Telegram + Claude Code systemMessage)

**Result by Sunday evening:** Ambient fires catches, Hermes orchestrates delivery and execution, Claude Code acts. The twin is alive.

---

## What NOT to Build

### Don't revisit the LoRA training path
The project already concluded "data + retrieval > the weak fine-tune" (README). The MLX LoRA pipeline in `train/` is a proof-of-pipeline. Don't spend weeks retraining it. The twin is a context-assembly play, not a weights play. Hermes + Claude Code give you a much better "twin" than a LoRA ever will — Claude's base capabilities + Ambient's retrieved context + Hermes memory's identity layer > any fine-tune on a small corpus.

### Don't duplicate Ambient's embedding index in Hermes
Ambient's sqlite-vec + Ollama embeddings are purpose-built for this. Don't try to re-implement semantic search in Hermes. Use Ambient as the retrieval layer; Hermes as the orchestration layer.

### Don't try to make Ambient push to multiple surfaces directly
Ambient's menubar is fine for in-flow nudges. But for anything that needs Telegram/Discord/email/kindling/kanban — that's Hermes's job. Don't bolt a delivery layer onto Ambient; use Hermes's existing gateway.

### Don't over-engineer the twin eval
The `twineval.py` module is elegant but comparing "Ambient-context-assembled Claude" vs "bare Claude" isn't meaningful once Hermes is in the loop. The eval that matters is: "did the catch → Hermes → Claude Code pipeline actually do the thing I wanted?" Measure that via catch outcomes (acted/ignored) fed back into `engine/learn.py`.

### Don't add more trigger types
24 trigger types is already rich. Don't add more until the existing ones have execution paths. The gap isn't "we need to detect more things" — it's "we need to act on what we detect."

---

## Open Questions & Risks

1. **OAuth / auth bridging:** Ambient's enrich module polls Google Cal and MS Graph. If Hermes dispatches Claude Code to act on catches (e.g., "draft a follow-up email"), Claude Code needs the right MCPs (Gmail, etc.) and the right permissions. Verify the MCP stack is aligned.

2. **Rate limits on Claude Code:** Hermes dispatching Claude Code for every actionable catch could burn through rate limits. Need a priority queue — only dispatch for high-confidence catches (acted rate > threshold from `learn.py`).

3. **Ambient brain uptime:** The brain is a Python service. If it's not running, catches don't fire. Hermes cron + Ambient webhook requires both to be up. Consider making Ambient brain a LaunchAgent (already done per `make install-agents`) and adding a health-check cron in Hermes.

4. **Catch dedup across both systems:** If Ambient fires a catch AND Hermes has it in kanban, dedup via `catch_id`. Don't create duplicate kanban tasks for the same catch.

5. **Privacy / encryption:** Ambient's store is SQLCipher-encrypted. Hermes MCP queries go through the Ambient MCP server (which holds the decryption key). Verify the MCP server is loopback-only and never exposed off-device. Don't accidentally create an unencrypted path.

6. **The "twin" identity question:** Hermes memory stores "how the user works." Ambient stores "what the user does." When both feed into Claude, who is "the user" in the composed persona? Answer: Hermes memory is the identity layer (stable, curated), Ambient is the episodic layer (changing, contextual). The twin is the union, not either alone.

---

## Architecture After Coupling

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              AMBIENT (perception)                           │
│                                                                             │
│  Swift capture agent → NDJSON spool → SQLite+sqlite-vec (SQLCipher)        │
│       │                                                                     │
│       ▼                                                                     │
│  Ingest + 24 trigger types → catches                                       │
│       │                                                                     │
│       ▼                                                                     │
│  MCP server (read-only)          Surfacing API (:8765)                     │
│  [get_focus, get_context,        [list_catches, get_bundle,                │
│   get_meeting_prep, ...]          act, grade, coach]                        │
│                                                                             │
│  LoRA twin (MLX) — optional, context-assembly fallback                     │
│  Corner — live coaching hooks                                              │
└────────────────────┬──────────────────────┬─────────────────────────────────┘
                     │ MCP tools            │ webhooks/kamban API
                     ▼                      ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                           HERMES AGENT (orchestration)                      │
│                                                                             │
│  Cron jobs (scheduled reflections, memory sync, health checks)             │
│  Memory (identity layer: preferences, lessons, corrections)                │
│  Skills (procedural memory: how to do recurring patterns)                  │
│  Kanban (task queue: dispatched to workers, retry, completion)             │
│  Gateway (delivery: Telegram, Discord, email, etc.)                        │
│  Webhooks (Ambient push → Hermes routing)                                  │
│  delegation (spawn subagents or Claude Code)                               │
│                                                                             │
│  Cheap model (Qwen/OpenRouter) as orchestrator                             │
└────────────────────┬────────────────────────────────────────────────────────┘
                     │ claude -p (or interactive tmux)
                     ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                         CLAUDE CODE (execution)                             │
│                                                                             │
│  Expensive but capable. Executes the dispatched tasks:                     │
│    - Drafts the follow-up email                                            │
│    - Continues the abandoned code session                                  │
│    - Pre-briefs for the upcoming meeting                                   │
│    - Acts on the decision_prompt with ambient context                      │
│                                                                             │
│  Has access to: Gmail, GCal, Drive, Notion, Airtable, Affinity MCPs       │
│  Ambient MCP also available (pulled via Hermes or directly)                │
│                                                                             │
│  Corner hooks: live coaching from Ambient during sessions                  │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## Conclusion

The Ambient project isn't dead. It's a mature perception layer waiting for an execution + delivery layer. Hermes IS that layer. Claude Code is the hand.

The coupling is not "integrate three systems" — it's "Ambient perceives, Hermes orchestrates, Claude Code acts." Each system does what it's already best at, with clean interfaces (MCP, webhooks, kanban) between them.

The weekend demo: register Ambient as an MCP server in Hermes (one command), set up a daily briefing cron (one config), write a 100-line catch dispatcher (one afternoon). By Sunday evening, catches fire, Hermes routes them, Claude Code executes, and the "the user twin" is actually doing things for you.

The LoRA training path was a detour. The twin was always going to be a retrieval + orchestration play. Hermes + Claude Code finish what Ambient started.
