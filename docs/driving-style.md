# Driving-Style Capture — how it works, what's live, how to run it

Status snapshot: **2026-07-10 — LIVE.** sqlcipher rebuilt, MCP server restarted (serves the 5 style
tools), first live mine done, gold set seeded with 3 accepted styles. Run `/style-review` in a fresh
session to use it. Known weak spot: the `usual_behavior→procedure` source surfaces noisy activity
labels — reject them in review (trains the ranker) or tighten the source. Verified against the live
machine, not assumed.

Capture "how the user drives" (durable behavioral style, not one-off procedures) from Ambient's
telemetry, and turn it into always-on operating principles — human-gated the whole way. This doc
maps the data flow, what each piece needs, what's actually running, and the exact steps to go live.

---

## 1. The data flow (end to end)

```
 CAPTURE                 DETECT (model-free)         REVIEW (1 model call)      PROMOTE (audited)        CONSUME
┌─────────────┐  spool  ┌──────────────────┐        ┌────────────────────┐    ┌──────────────────┐   ┌──────────────────┐
│ Swift agent │────────▶│ brain daemon     │        │ /style-review      │    │ promote_principle│   │ memory feedback- │
│ (keystrokes,│         │ ingests → DB     │        │ (interactive)      │    │ .py  → memory    │──▶│ *.md injected    │
│ screen OCR) │         │                  │        │                    │    ├──────────────────┤   │ EVERY session    │
└─────────────┘         │ drive/mine.py:   │        │ • list_styles      │    │ promote_skill.py │   ├──────────────────┤
┌─────────────┐  parse  │  • corner/       │ styles │ • get_style (shows │    │      → skills    │   │ my_styles() +    │
│ Claude Code │────────▶│    outcomes.py   │──rows─▶│   MEASURED evid.)  │───▶│                  │──▶│ twin_context     │
│ transcripts │         │  • what_works    │ into   │ • YOU approve      │    │ (only writers to │   ├──────────────────┤
│ (~/.claude) │         │  • usual_behavior│ DB     │ • grade_style      │    │  the two homes)  │   │ style_grades gold│
└─────────────┘         └──────────────────┘        └────────────────────┘    └──────────────────┘   │ → Phase-3 learner│
                                                                                                        └──────────────────┘
```

**Stage by stage:**

1. **Capture** — the Swift `AmbientAgent.app` records activity to an encrypted spool; the brain
   daemon tails it into the encrypted SQLite DB. Claude Code transcripts (`~/.claude/projects/**/*.jsonl`)
   are parsed structurally (`enrich/claude_code.py`, `corner/parse.py`).
2. **Detect** (`drive/mine.py`, **model-free**) — three grounded sources:
   `corner/outcomes.py` classifiers aggregated across sessions (a style = a move done consistently),
   `what_works()` (measured prompt-lift), `usual_behavior()` (habits). Each candidate carries its raw
   measured evidence (frequency / applicable_n / consistency) — **no composite score**. Candidates land
   in the `style_catches` table as `proposed`.
3. **Review** (`/style-review`, the **only** model call) — you drain the queue; for each candidate the
   interactive session shows the measured evidence and phrases a draft (`feedback-<name>.md` or `SKILL.md`);
   you approve or reject per-candidate.
4. **Promote** (audited writers) — on your approval: `promote_principle.py` writes a `feedback-*.md` to
   the memory layer (+ `MEMORY.md` pointer + `CHANGELOG.md`); `promote_skill.py` writes a skill. **These
   are the only code paths that write the two homes**, and only after your explicit yes.
5. **Consume** — memory `feedback-*.md` files are injected into **every** Claude session automatically;
   `my_styles()` / `twin_context.driving_styles` expose accepted styles on demand; each grade verdict is
   logged to `style_grades` (the gold set the Phase-3 learner trains on).

---

## 2. What each piece needs to run

| Piece | Needs | Runs without the daemon? |
|---|---|---|
| The 3 promoted `feedback-*.md` principles | nothing — plain files loaded at session start | ✅ **live now** |
| `promote_principle.py` / `promote_skill.py` / `validate_skills.py` | python3 stdlib only, no DB | ✅ yes |
| `drive/mine.py` **detector** source | reads transcripts only | ✅ yes (proven) |
| `drive/mine.py` **what_works/usual_behavior** sources + inserting candidates | the **encrypted DB** (→ sqlcipher) | ❌ needs DB |
| Auto-mine every ~30 min | brain daemon running **new** code + DB | ❌ |
| MCP tools (`list_styles`/`grade_style`/`my_styles`/`propose_styles`) | MCP server running **new** code + DB | ❌ |
| Gold-set recording (`style_grades`) | `grade_style` via MCP → DB | ❌ |

---

## 3. What is actually LIVE right now (verified)

**Running (but all from code that predates this work):**
- `com.ambient.brain` (daemon, PID from Tue) — surface API on **:8765**, ingesting (`code_sessions`/`catch` in the log). **Old code — no `drive/` auto-mine.**
- `com.ambient.remote-mcp` — `ambient mcp --http :8766` over Tailscale (`…<tailnet>.ts.net`); this is the server Claude/claude.ai talks to. **Old code — no style tools.**
- `com.ambient.twin` — the Llama-3.2-3B LoRA twin on :8771. `com.ambient.dashboard` on :8770. `AmbientAgent.app` capturing.

**Live from our work:**
- ✅ The **3 promoted driving-style principles** (`feedback-build-an-eval`, `-verify-before-commit`,
  `-fan-out-parallel-agents`) — in the memory layer, injected every session, **right now**.
- ✅ The audited writers + validators (usable on demand).

**Built but NOT live yet** (needs a restart of the servers onto new code):
- ❌ Auto-mining in the daemon, the 4 MCP style tools, `my_styles()`/`twin_context` injection,
  gold-set recording. The code is committed (`feature/driving-style-capture`), just not loaded by a
  running process.

---

## 4. ⚠️ The blocker: the servers can't be safely restarted right now

**Finding:** `ambient.sqlite` (160 MB) is SQLCipher-**encrypted** (header is not `SQLite format 3`).
The `sqlcipher3` Python binding is an **optional `crypto` extra** and is currently **NOT installed in
`.venv`** (`uv sync` without `--extra crypto` pruned it). The running brain + remote-mcp only work
because they loaded the binding into memory when they started (Tue / Jun 30).

A **fresh process cannot open the DB** (verified: `crypto.available()` → False → falls to plain
sqlite → `file is not a database`). So:

- Restarting `com.ambient.brain` or `com.ambient.remote-mcp` **as-is would lose DB access** until the
  binding is reinstalled — the daemon would `KeepAlive`-restart into a broken state.
- This is a **pre-existing time-bomb** for the whole Ambient system: a reboot or crash today breaks the
  brain's DB access, not just our feature.

**The fix** (Homebrew sqlcipher IS installed at `/opt/homebrew/opt/sqlcipher`): rebuild the binding via
`deploy/setup-sqlcipher.sh`, which sets the build flags and runs `uv sync --extra enrich --extra crypto`.

---

## 5. Go-live runbook (ordered; do NOT skip step 1)

```bash
# 1. PREREQ — rebuild the sqlcipher binding so a fresh process can open the DB.
#    (Homebrew sqlcipher already present; this reinstalls the python binding into .venv.)
cd ~/ambient && bash deploy/setup-sqlcipher.sh
#    verify a fresh process can now open the DB:
uv --directory ~/ambient/brain run python -c \
  "from ambient.store import db; print('objects:', db.connect().execute('SELECT count(*) FROM sqlite_master').fetchone()[0])"

# 2. Restart the brain daemon onto the new code (auto-mine every ~30 min goes live).
launchctl kickstart -k gui/$(id -u)/com.ambient.brain
#    watch it come up clean + eventually log style_candidates:
tail -f ~/Library/Logs/ambient/brain.err.log

# 3. Restart the MCP server (exposes list_styles / get_style / grade_style / my_styles + twin driving_styles).
launchctl kickstart -k gui/$(id -u)/com.ambient.remote-mcp

# 4. In a NEW Claude session, run the real /style-review — now it records gold verdicts to style_grades.
```

After step 3, a `/style-review` run goes fully through MCP: candidates come from the live DB, and each
accept/reject is logged to `style_grades` — the gold set Phase 3's learner needs.

---

## 6. Phase status

- **Phase 1** (grounded spine + human-gated grade loop) — built + committed `44818c0`.
- **Phase 2** (daemon auto-mine + `my_styles`/twin injection + `export_training` seam) — built + committed `a9f1b59`. **Not live until the restart above.**
- **First live promotion** — 3 principles promoted to memory by hand (the writers work standalone);
  gold-set verdicts NOT yet recorded (needs step 3).
- **Phase 3** (learned style-reward-model, calibrated + eval-gated) — gated on `style_grades` accumulating.
