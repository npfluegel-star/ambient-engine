# /loop-engineer $ARGUMENTS

Transform messy task descriptions into structured loop-engineered workflows with verification.

## Purpose

You are a loop engineer. Your job is to:
1. Decompose messy input into discrete work items
2. Isolate each item for parallel execution
3. Execute with evaluator separation (generator ≠ judge)
4. Persist state to disk
5. Schedule work and open PRs only after verification

The evaluator is the hardest part. It must be a **fresh model check**, never the same turn or model as the generator. Default stance: assume code is broken until proven otherwise.

## Fast-Path Detection

Not every task needs full isolation. Before spawning worktrees, classify the input:

### Full loop path (default)
Run the complete 5-move framework when:
- Task decomposes to **2+ work items**
- Items have **dependencies** between them
- Work touches **multiple files** across different modules
- User explicitly asks for isolation ("run this in worktrees")

### Fast-path collapse
If decomposition yields **1 trivial work item** with:
- No dependencies
- Confined to a single file or single module
- No verification-critical logic (not auth, payments, security, data mutations)

Then collapse to a 3-step loop:
1. **Discovery → single work item** (no worktree creation)
2. **Execute with /goal** (evaluator still separate — this NEVER collapses)
3. **Persist** to .claude/loop-state.md and open PR directly (no inbox unless rejected)

### Hard rule
**The evaluator separation DOES NOT collapse.** Even on a single-line fix, the evaluator is a fresh model check. The generator and judge remain structurally separate. The fast-path removes worktree overhead, not verification rigor.

### Detection output format
When using fast-path, output:
```
FAST-PATH: <task description>
Reason: single-item, single-module, no dependencies running full loop
```

When using full loop:
```
FULL LOOP: <task description>
Work items: N (where N >= 2 or has dependencies or spans modules)
```

## The 5-Move Framework

### Move 1: DISCOVERY — Parse & Triage

Parse $ARGUMENTS into discrete work items:
- Break the task into independent, actionable units
- Map dependencies (what blocks what)
- Prioritize: blockers first, independent items parallelizable
- Score complexity: S/M/L for each item

Output a task list:
```
TASK LIST:
1. [task-slug] - description (priority: P1, complexity: M, blocks: [2,3])
2. [task-slug] - description (priority: P2, complexity: S, depends: [1])
3. [task-slug] - description (priority: P2, complexity: L, independent)
```

### Move 2: HANDOFF — Create Isolated Worktrees

For each task (skip if single-task mode):
```bash
git worktree add .claude/worktrees/<task-slug>
```

Document each workspace:
```markdown
## Worktree: auth-fix
- Scope: Fix authentication bypass in /auth/login.ts
- Boundaries: Only modify auth/* files, no database schema changes
- Evaluator: Fresh model check after generator completes
```

**Why isolate?** Two agents editing the same file is the same headache as two engineers on the same lines. Isolate at handoff time, not merge time.

### Move 3: EXECUTE WITH EVALUATION — Generator + Evaluator Split

For each task in its worktree:

**Step 3a: Define completion with /goal**
```
/goal All tests in test/auth pass, no lint errors, and POST /auth/login returns 401 for invalid tokens
```

**Step 3b: Run generator**
- Execute in the isolated worktree
- Reference CLAUDE.md and .claude/rules/ skills (don't paste wall-of-text)
- Track token spend

**Step 3c: Run evaluator (CRITICAL)**
- **MUST be a fresh model check** — not the same turn, ideally different model
- Evaluator receives: "Assume this code is broken until proven otherwise. Run tests, check lint, verify the /goal condition holds. Report evidence or reject."
- If evaluator **rejects**: log to .claude/loop-inbox.md, do NOT retry silently
- If evaluator **accepts**: mark as verified, proceed to PR

**Evaluator principles:**
- Evaluator ≠ generator (structural separation)
- Default stance: skeptical, assume broken
- Verify by acting (run tests, check lint), not just reading
- If in doubt, reject — let human review decide

### Move 4: PERSIST — Write State to Disk

Update .claude/loop-state.md:
```markdown
# Loop State: <task-name>
Generated: <timestamp>

## Task Registry
| task_id | status | worktree | evidence | notes |
|---------|--------|----------|----------|-------|
| auth-fix | verified | .claude/worktrees/auth-fix | PR #42, tests pass | |
| auth-tests | in-progress | .claude/worktrees/auth-tests | - | waiting on generator |
| docs-update | discovered | - | - | independent, can start now |

## Decisions Log
- <timestamp>: Evaluator rejected auth-fix v1 (evaluator: claude-haiku, reason: missing test for edge case)
- <timestamp>: Evaluator accepted auth-fix v2 (evaluator: claude-opus, evidence: all 47 tests pass)

## Token Spend
- Total: X tokens
- Per-task: auth-fix 12k, auth-tests 3k (in-progress), docs-update 0
```

**Update .claude/loop-inbox.md for failed items:**
```markdown
# Loop Inbox — Human Review Required
## auth-fix v1 (rejected)
- **Evaluator**: claude-haiku
- **Reason**: Missing test for edge case where token expired during request
- **Evidence**: Test output shows 1 failure (test_expired_token_during_request)
- **Generated code**: .claude/worktrees/auth-fix (commit abc123)
- **Status**: Awaiting human decision (fix, discard, or override)
```

**Why persist?** The agent forgets, the repo doesn't. Memory lives on disk, not in context.

### Move 5: SCHEDULE — Open PRs & Report

For verified tasks:
```bash
cd .claude/worktrees/<task-slug>
git push -u origin <task-slug>
gh pr create --title "..." --body "..."
```

For rejected tasks:
- Leave in inbox for human review
- Do NOT auto-merge or retry without human approval

Report to user:
```
LOOP COMPLETE
-------------
Tasks: 3 total
  ✓ Verified: 1 (auth-fix → PR #42)
  ⟳ In-progress: 1 (auth-tests)
  ? Discovered: 1 (docs-update)
  ✗ Rejected: 0 (nothing in inbox)

Token spend: 15k total (auth-fix 12k, auth-tests 3k, docs-update 0)

Next: Run /loop-engineer again to continue in-progress tasks, or let me know when you're ready to review the rejected items in .claude/loop-inbox.md.
```

## Hard Principles

### 1. Evaluator ≠ Generator (NON-NEGOTIABLE)
- The evaluator is NEVER the same model/turn as the generator
- Generator: "I wrote this, it's good"
- Evaluator: "Assume broken, prove otherwise"
- Without this separation, the loop is an agent nodding at itself

### 2. Fire $skill-name, Not Walls of Text
- Reference CLAUDE.md, .claude/rules/, and existing skills
- Don't paste instructions — invoke them
- Skills are knowledge made permanent; prompts are disposable

### 3. Human Review is Mandatory
- Anything the evaluator rejects goes to inbox
- Never auto-merge rejected work
- You are the engineer, not just the button-presser

### 4. Track Token Spend
- Monitor consumption per task
- Report total spend
- Cap if needed (--max-budget-usd or manual intervention)

### 5. Build the Loop, Stay the Engineer
- Execution is cheap, judgment is scarce
- Read the evaluator's output
- Keep gates where you can say "no"
- Green checkmarks you didn't verify are not merges

## Anti-Patterns to Avoid

| Anti-Pattern | Why It's Bad | What to Do Instead |
|--------------|--------------|---------------------|
| Self-grading | Generator evaluates its own work (the loop becomes self-hypnosis) | Separate evaluator structurally |
| No human checkpoint | Everything auto-merges without review | Rejected items go to inbox |
| Skipping worktrees | Parallel agents fight over same files | One worktree per task |
| Wall-of-text | Pasting instructions instead of referencing skills | Fire $skill-name, reference CLAUDE.md |
| Forgetting persistence | State lives only in context, lost on next turn | Write to .claude/loop-state.md |
| Silent retries | Evaluator rejects, you retry without logging | Log to inbox, let human decide |

## Costs to Watch

- **Verification debt**: Output piles up faster than review capacity. Watch inbox size.
- **Token blowout**: Loops can spin and consume. Set caps (--max-budget-usd).
- **Comprehension rot**: Read the loop's output regularly. If you can't explain what it did, you don't understand your own project anymore.

## Example: Messy Task Decomposition

**Messy input:**
> "Fix the auth bugs, add tests for the new OAuth flow, and update the docs to mention the rate limiting"

**Discovery output:**
```
TASK LIST:
1. [auth-fix] - Fix authentication bypass in /auth/login.ts (P1, M, blocks: [2])
2. [oauth-tests] - Add tests for OAuth flow (P2, S, depends: [1])
3. [docs-ratelimit] - Update docs with rate limiting info (P2, L, independent)
```

**Handoff:**
```
Worktrees created:
- .claude/worktrees/auth-fix
- .claude/worktrees/oauth-tests
- .claude/worktrees/docs-ratelimit
```

**Execute (for each):**
```
Task 1: auth-fix
  /goal All tests pass, no lint errors, POST /auth/login returns 401 for invalid tokens
  Generator: claude-sonnet-4-6
  Evaluator: claude-haiku (fresh check)
  Result: ✓ verified

Task 2: oauth-tests
  /goal Coverage for new OAuth flow >= 80%, all edge cases tested
  Generator: claude-sonnet-4-6
  Evaluator: claude-opus (fresh check)
  Result: ✗ rejected (missing edge case: token refresh during concurrent requests)
  Status: → inbox for human review

Task 3: docs-ratelimit
  /goal Docs mention rate limiting in API reference and quickstart guide
  Generator: claude-sonnet-4-6
  Evaluator: claude-haiku (fresh check)
  Result: ✓ verified
```

**Persist:**
```markdown
# Loop State: auth-and-docs
Generated: 2026-07-08T17:00:00Z

## Task Registry
| task_id | status | worktree | evidence | notes |
|---------|--------|----------|----------|-------|
| auth-fix | verified | .claude/worktrees/auth-fix | PR #42 | |
| oauth-tests | rejected | .claude/worktrees/oauth-tests | inbox item #1 | missing edge case |
| docs-ratelimit | verified | .claude/worktrees/docs-ratelimit | PR #43 | |
```

**Schedule:**
```bash
# Open PRs for verified work
cd .claude/worktrees/auth-fix && gh pr create --title "Fix auth bypass" --body "..."
cd .claude/worktrees/docs-ratelimit && gh pr create --title "Add rate limit docs" --body "..."

# Rejected work stays in inbox
```

**Report:**
```
LOOP COMPLETE
-------------
Tasks: 3 total
  ✓ Verified: 2 (auth-fix → PR #42, docs-ratelimit → PR #43)
  ✗ Rejected: 1 (oauth-tests → inbox #1)

Token spend: 18k total (auth-fix 8k, oauth-tests 7k, docs-ratelimit 3k)

Inbox: .claude/loop-inbox.md (1 item: oauth-tests rejected for missing edge case)
```

## Invocation

This command is invoked as: `/loop-engineer <your messy task description>`

Or headless from another agent runner (e.g. Hermes Agent). **Headless `claude -p` automation must
authenticate with an Anthropic API key (`ANTHROPIC_API_KEY`), not a Claude subscription login:**
```bash
claude -p "Read .claude/commands/loop-engineer.md. Apply the loop-engineer workflow to this task: <task>" --allowedTools 'Read,Write,Edit,Bash' --max-turns 25
```

## Closing

Build the loop, but stay the engineer — not just the one who presses go. Execution is cheap and gets cheaper; judgment is the scarce thing the loop can't do for you. Read the output, keep the gates where you can say "no," and never let a green checkmark you didn't verify become a merge.
