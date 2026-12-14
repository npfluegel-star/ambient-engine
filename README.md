# Ambient

**In plain terms.** Ambient remembers what you've been working on (which projects, which threads you dropped, what's on your calendar) and hands that context to your AI assistant, so you don't start every conversation from zero. Everything stays on your own Mac.

On top of it sits a set of guardrails for letting AI agents work unattended. Agents earn more autonomy only as their measured track record supports it. Anything that can't be undone (sending, deleting, deploying) always needs a human yes. And **the Flower** sizes each request and spins up the right team for it: a single builder with a critic for small jobs, and a full team with scouts exploring alternatives for big ones.

---

A local-first **personal context engine** for macOS, and the autonomous-agent orchestration layer that grew on
top of it.

A Swift login agent captures what you do on your Mac (window focus, dwell time, idle state, calendar, and
optionally keystrokes and screen OCR). A Python "brain" tails that stream into an encrypted local SQLite store,
detects moments that matter ("you just came back to a thread you dropped three days ago"), and serves everything
to Claude through a **local MCP server**. A small open-source model (Ollama) runs the always-on part; Claude is
only ever used interactively, as the workhorse, with context handed to it already assembled.

The second half of the repo is an experiment in **making autonomous coding agents safe to leave running**:
a judgment gate (the Standard), a concurrent agent swarm that sizes itself (the Flower), an autonomy ladder that
autonomy has to *earn*, routing that ties autonomy to reversibility, and a default-deny wall around anything
outward-facing.

> **Single-user personal tool.** Ambient records the screen, keystrokes, window focus and calendar of the
> machine it runs on. Run it only on your own machine, on your own data. No captured data is included in this
> repository; all test fixtures are synthetic.

## Why it is interesting

- **Verifier-first autonomy.** The working assumption is that the bottleneck for self-improving agent systems is
  not generation but *verification*. So the judge is built first and made structurally unrewritable: the
  self-improvement path (`engine/self_improve.py`, `engine/selfrewrite.py`) can never touch the oracle, the gate or
  the critic, and promotions need a **sealed, hash-pinned oracle** written by someone other than the candidate
  (`store/oracle.py`, `engine/promote_gate.py`).
- **The Standard: a floor and a ceiling.** `engine/redline.py` is the floor (patterns the user reliably rejects,
  checked live before work is called done). `engine/ceiling.py` is the ceiling (moves the user endorses but
  under-uses, surfaced as "you could go bigger here"). `bin/standard` prints both so any external tool (a code
  reviewer, a Stop-hook gate) can check against the same standard.
- **The Flower: a swarm that blooms.** `engine/flower*.py`, `engine/substance.py`, `engine/scouts.py`,
  `engine/scout_mine.py`. Incoming intent is sized `none / bud / full`. A bud is one builder plus one critic; a
  full bloom adds scouts (generative "what if" agents running alongside the core), critics and speculators, all
  dropping results into a shared petal pool that a continuous selector cross-pollinates. A kill switch and a global
  budget ceiling are checked before every tick. Merges go through one script (`bin/flower-merge`) that structurally
  cannot target `main`.
- **Autonomy is earned and reversible.** `engine/autonomy.py` computes a trust rung from measured precision and
  acceptance rates, capped by a ceiling the user sets. `engine/action_autonomy.py` applies a per-action-class
  numeric protocol. `engine/reversibility.py` only lets an action auto-execute if it can be rolled back cleanly.
  Push, send, delete and deploy always need approval, whatever their track record.
- **Default-deny wall.** Isolation contexts (`AMBIENT_CONTEXT`) namespace both the data directory and the Keychain
  service, so an agent bound to an experiment context cannot even *name* the default work context's data or
  credentials. Unknown connectors are blocked fail-closed (see `PILLAR1-CONNECTOR-ENFORCEMENT.md`). Privileged MCP
  tools need a server-side authority token, not a caller-supplied identity string (`ambient/authority.py`).
- **Honest measurement.** The repo keeps its own measurement history, failures included. For example, the redline
  gate docstring records live precision of 0.27 and recall of 0.01. The prompt router was re-scored on blind,
  pre-registered label sets after its tuning-set number turned out to be a fit statistic. See
  `METRIC-PROVENANCE.md`.

## Architecture

```
agent/    Swift login agent: NSWorkspace focus/dwell, AX window titles, IOKit idle/sleep/wake,
          optional CGEventTap keystrokes + ScreenCaptureKit/Vision OCR, menubar, global pause hotkey.
          Writes an append-only, per-line AES-GCM encrypted NDJSON spool (secrets redacted first).
brain/    Python 3.12 service
  ingest/   spool tailer -> SQLite (WAL, optional SQLCipher) + sqlite-vec, exactly-once ingest
  enrich/   read-only calendar pollers (EventKit, MS Graph, Google), Claude Code transcript reader
  engine/   triggers/catches, entity resolution, retrieval, the Standard, the Flower, autonomy,
            reversibility, guardrails, self-improve cage, tournaments, eval harnesses
  store/    schema + typed stores (catches, judgments, episodes, oracle, petal pool, budgets, ...)
  mcp/      FastMCP server (~120 tools), stdio and an optional OAuth-gated HTTP mode
  hermes/   optional dispatcher that hands catches to a local Hermes Agent kanban
deploy/   LaunchAgents, Claude Code hooks (prompt router, redline gate, session brief), install scripts
claude/   Claude Code slash commands (/flower, /autoloop, /brace, /scout, /plan, /loop-engineer, ...)
          and agent definitions (scout, tool-scout, checkpoint-surrogate)
dashboard/ optional private dashboard fed a curated, zero-secrets snapshot
train/    optional on-device MLX LoRA fine-tuning on your own exported corpus
```

Capture flows agent to brain over the spool. Surfacing flows brain to agent over `localhost:8765`. Any Claude
Code session pulls context from the local MCP server.

## Running it

Requirements: macOS 14+, Swift toolchain, [uv](https://github.com/astral-sh/uv), Python 3.12, and optionally
Ollama and Homebrew `sqlcipher`.

```sh
make brain-sync      # Python env (uv, CPython 3.12)
make brain-init      # create the local store
make test            # brain test suite
make agent-build     # build the Swift capture agent
```

Then see `SETUP.md` for permissions, Ollama, calendar OAuth, registering the MCP server with Claude Code, and the
optional dashboard. Configuration is via environment variables; see `.env.example`.

To install the slash commands and agents into Claude Code, copy `claude/commands/*.md` to
`~/.claude/commands/` and `claude/agents/*.md` to `~/.claude/agents/` (`deploy/install-launchagents.sh` does
this as part of a full install).

## Status and limits

- Built and run daily on one machine for several months. Brain suite: 1,413 passed, 2 skipped. `swift build`
  succeeds.
- It is a personal research system, not a product. Expect sharp edges and hard-coded assumptions such as
  Pacific time for the briefing hour and an 18 GB RAM budget for local models.
- The evaluation fixtures under `brain/tests/` (routing label sets, bloom calibration and pointer eval) are
  **synthetic stand-ins** generated from templates. The original sets were real prompts and were removed for the
  public release. Tests that assert score floors against them are smoke checks only; the real measurements are
  described in prose in the docs.
- Several subsystems are honestly documented as built-but-dormant (waiting on enough labeled data to be useful).
  The docstrings say which.
- The slash commands assume Claude Code running **interactively**. Anything that drives `claude -p` headlessly
  should authenticate with an Anthropic API key, not a subscription login.

## License

MIT. See `LICENSE`.
