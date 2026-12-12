-- Ambient core schema (v1). Applied idempotently on `ambient brain --init`.
-- The sqlite-vec virtual table is created separately in db.py (needs the
-- loadable extension); everything here is plain SQLite + FTS5.

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- Entities: companies / people / docs the activity resolves to.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS entities (
    id         INTEGER PRIMARY KEY,
    canonical  TEXT NOT NULL UNIQUE,     -- e.g. "Acme Corp"
    kind       TEXT NOT NULL DEFAULT 'unknown',  -- company | person | doc | unknown
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS entity_aliases (
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    alias     TEXT NOT NULL,
    UNIQUE(alias)
);

-- ---------------------------------------------------------------------------
-- Captured events (from the Swift agent via the NDJSON spool).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS events (
    rowid_alias  INTEGER PRIMARY KEY,    -- ties to vec_events.rowid
    id           TEXT NOT NULL UNIQUE,   -- uuidv7 from the agent; dedup key
    ts           TEXT NOT NULL,          -- ISO-8601 with tz
    type         TEXT NOT NULL,          -- focus_switch|dwell_tick|idle|sleep|wake
    app          TEXT,                   -- bundle id
    app_name     TEXT,
    window_title TEXT,                   -- nullable (AX may be unavailable)
    text         TEXT,                    -- v2: OCR'd screen / buffered keystrokes
    dwell_seconds INTEGER NOT NULL DEFAULT 0,
    prev_app     TEXT,
    is_idle      INTEGER NOT NULL DEFAULT 0,
    source       TEXT NOT NULL DEFAULT 'agent',
    schema_v     INTEGER NOT NULL DEFAULT 1,
    entity_id    INTEGER REFERENCES entities(id) ON DELETE SET NULL,
    embedded     INTEGER NOT NULL DEFAULT 0,   -- 0 until vec row written
    llm_tried    INTEGER NOT NULL DEFAULT 0,   -- 1 once LLM entity-proposal ran
    session_id   INTEGER,                      -- activity session this belongs to
    ingested_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE INDEX IF NOT EXISTS idx_events_ts        ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_type      ON events(type);
CREATE INDEX IF NOT EXISTS idx_events_entity    ON events(entity_id);
CREATE INDEX IF NOT EXISTS idx_events_embedded  ON events(embedded);

-- Keyword search over the human-readable text of an event. Content-bearing
-- (stores its own copy) so DELETE/UPDATE and snippet() work; we key rows by the
-- matching events.rowid_alias.
CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
    text,
    tokenize='unicode61'
);

-- ---------------------------------------------------------------------------
-- Enrichments (read-only connector data, e.g. calendar events).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichments (
    id           TEXT PRIMARY KEY,       -- "<source>:<provider id>"
    source       TEXT NOT NULL,          -- ms | google
    kind         TEXT NOT NULL,          -- calendar_event
    title        TEXT,
    start        TEXT,                   -- ISO-8601
    "end"        TEXT,
    attendees    TEXT,                   -- JSON array of strings
    organizer    TEXT,
    location     TEXT,
    body_preview TEXT,
    entity_id    INTEGER REFERENCES entities(id) ON DELETE SET NULL,
    pulled_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    schema_v     INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_enrichments_start  ON enrichments(start);
CREATE INDEX IF NOT EXISTS idx_enrichments_entity ON enrichments(entity_id);

-- ---------------------------------------------------------------------------
-- Catches (assembled context bundles surfaced to the user / Claude).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS catches (
    catch_id        TEXT PRIMARY KEY,    -- uuidv7
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    trigger         TEXT NOT NULL,       -- meeting_reentry | entity_reentry
    headline        TEXT,
    entity_id       INTEGER REFERENCES entities(id) ON DELETE SET NULL,
    rationale       TEXT,
    window_from     TEXT,
    window_to       TEXT,
    suggested_prompt TEXT,
    summary         TEXT,
    payload         TEXT NOT NULL,       -- full ContextBundle JSON
    status          TEXT NOT NULL DEFAULT 'new',  -- new|surfaced|acted|dismissed
    feedback        TEXT,                -- optional 👎 note: why it wasn't useful
    relevance       REAL,                -- twin's will-act score (NULL = unscored)
    dedup_key        TEXT UNIQUE,         -- prevents re-emitting the same catch
    schema_v        INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_catches_status     ON catches(status);
CREATE INDEX IF NOT EXISTS idx_catches_created_at ON catches(created_at);

-- Activity sessions: contiguous runs of events in one app/entity, with a
-- derived ACTION label — the "I do XX in YY at ZZ" behavioral unit.
CREATE TABLE IF NOT EXISTS sessions (
    id          INTEGER PRIMARY KEY,
    start_ts    TEXT NOT NULL,
    end_ts      TEXT NOT NULL,
    app         TEXT,
    app_name    TEXT,
    entity_id   INTEGER REFERENCES entities(id) ON DELETE SET NULL,
    event_count INTEGER NOT NULL DEFAULT 0,
    dwell_seconds INTEGER NOT NULL DEFAULT 0,
    sample_text TEXT,                          -- titles/OCR sampled for labeling
    action      TEXT,                          -- LLM-derived: "reviewing a PR"
    category    TEXT,                          -- dealflow|building|comms|... (rules)
    weekday     INTEGER,                        -- 0=Mon .. 6=Sun (local)
    hour        INTEGER,                        -- local hour of start
    labeled     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- Per-local-day rollup of work metrics (the "Whoop for work" scorecard).
CREATE TABLE IF NOT EXISTS daily_stats (
    date             TEXT PRIMARY KEY,          -- local YYYY-MM-DD
    computed_at      TEXT NOT NULL,
    active_minutes   INTEGER NOT NULL DEFAULT 0,
    deepwork_minutes INTEGER NOT NULL DEFAULT 0,-- minutes in work stretches >= 15 min
    context_switches INTEGER NOT NULL DEFAULT 0,
    focus_score      INTEGER NOT NULL DEFAULT 0,-- DEPRECATED: do not surface. A
                                                -- deepwork/active ratio that FELL as
                                                -- real output rose (-0.43 corr with
                                                -- active minutes). Kept so the
                                                -- historical trend still reads; the
                                                -- payload facts supersede it.
    meetings         INTEGER NOT NULL DEFAULT 0,
    time_by_category TEXT,                       -- JSON {category: minutes}
    top_entities     TEXT,                       -- JSON [{name, minutes}]
    payload          TEXT                        -- JSON full rollup: adds
                                                 -- deepwork_sessions,
                                                 -- longest_block_minutes/_category,
                                                 -- thrash_count
);
CREATE INDEX IF NOT EXISTS idx_sessions_app     ON sessions(app_name);
CREATE INDEX IF NOT EXISTS idx_sessions_slot    ON sessions(weekday, hour);
CREATE INDEX IF NOT EXISTS idx_sessions_labeled ON sessions(labeled);

-- Structured Claude Code build signal, parsed from ~/.claude/projects transcripts.
CREATE TABLE IF NOT EXISTS code_sessions (
    session_id   TEXT PRIMARY KEY,
    project      TEXT,                       -- basename of cwd
    cwd          TEXT,
    git_branch   TEXT,
    started_at   TEXT,
    ended_at     TEXT,
    prompts      INTEGER NOT NULL DEFAULT 0,
    commands     INTEGER NOT NULL DEFAULT 0, -- Bash tool_use
    edits        INTEGER NOT NULL DEFAULT 0, -- Edit/Write/MultiEdit tool_use
    -- ORCHESTRATION TOPOLOGY (how the session was driven; instrument-now/learn-later):
    agents        INTEGER NOT NULL DEFAULT 0, -- Agent (subagent) spawns = fan-out width
    parallel_turns INTEGER NOT NULL DEFAULT 0, -- assistant turns issuing >1 concurrent tool_use
    max_parallel  INTEGER NOT NULL DEFAULT 0, -- widest single-turn tool_use fan (peak concurrency)
    plan_gates    INTEGER NOT NULL DEFAULT 0, -- ExitPlanMode uses = deliberate plan-then-act gates
    source_mtime REAL,                        -- file mtime at parse (re-parse if grown)
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_code_sessions_proj ON code_sessions(project);
CREATE INDEX IF NOT EXISTS idx_code_sessions_end  ON code_sessions(ended_at);

CREATE TABLE IF NOT EXISTS code_prompts (
    id             INTEGER PRIMARY KEY,
    session_id     TEXT,
    project        TEXT,
    ts             TEXT,
    text           TEXT,
    edits_after    INTEGER NOT NULL DEFAULT 0,  -- Edit/Write before the next prompt
    commands_after INTEGER NOT NULL DEFAULT 0,  -- Bash before the next prompt
    errors_after   INTEGER NOT NULL DEFAULT 0,  -- tool_result is_error count
    corrected      INTEGER NOT NULL DEFAULT 0   -- next prompt was a correction/retry
);
CREATE INDEX IF NOT EXISTS idx_code_prompts_proj ON code_prompts(project);
CREATE INDEX IF NOT EXISTS idx_code_prompts_sess ON code_prompts(session_id);

-- Full-text index over your prompts (sharper cross-project recall, bm25-ranked).
-- Content-bearing FTS5; kept in lockstep with code_prompts (which is delete+
-- reinserted per session reparse) via triggers keyed on code_prompts.id.
CREATE VIRTUAL TABLE IF NOT EXISTS code_prompts_fts USING fts5(
    text, tokenize='unicode61'
);
CREATE TRIGGER IF NOT EXISTS code_prompts_fts_ai AFTER INSERT ON code_prompts BEGIN
    INSERT INTO code_prompts_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS code_prompts_fts_ad AFTER DELETE ON code_prompts BEGIN
    DELETE FROM code_prompts_fts WHERE rowid = old.id;
END;

-- The "voice" corpus: real the user reference points from many sources (git commits,
-- shell, docs, messages, browser, email). Feeds the training corpus AND the retrieval
-- layer. Sensitive — encrypted at rest, never pushed.
CREATE TABLE IF NOT EXISTS voice (
    id     INTEGER PRIMARY KEY,
    ref    TEXT UNIQUE,            -- stable dedup key, e.g. "git:<sha>"
    source TEXT NOT NULL,          -- git | shell | doc | message | browser | email
    ts     TEXT,
    text   TEXT NOT NULL,
    meta   TEXT,                   -- JSON (repo, path, …)
    embedded INTEGER NOT NULL DEFAULT 0   -- 1 once embedded into vec_voice (hybrid recall)
);
CREATE INDEX IF NOT EXISTS idx_voice_source ON voice(source);

CREATE VIRTUAL TABLE IF NOT EXISTS voice_fts USING fts5(text, tokenize='unicode61');
CREATE TRIGGER IF NOT EXISTS voice_fts_ai AFTER INSERT ON voice BEGIN
    INSERT INTO voice_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS voice_fts_ad AFTER DELETE ON voice BEGIN
    DELETE FROM voice_fts WHERE rowid = old.id;
END;

-- Simple key/value for engine bookkeeping (last trigger scan, etc.).
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Distillation corpus: high-quality (task -> output) pairs captured from the BIG model
-- (nightly precompute) and interactive Claude (approved /twin-inbox drafts), used to
-- teach the small local twin the user's recurring tasks. Dedup on (task, source).
CREATE TABLE IF NOT EXISTS distill (
    id         INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    task       TEXT NOT NULL,
    output     TEXT NOT NULL,
    source     TEXT NOT NULL,
    UNIQUE(task, source)
);

-- Decision journal: the user's deal calls over time, for resurfacing + calibration.
-- Rows are written ONLY by interactive Claude (via the record_decision MCP tool) on the user's
-- confirmation — sourced from the Affinity stage / a Granola transcript / his words. The
-- brain's triggers only PROPOSE (catches); they never write here. Outcome columns are
-- filled later (at drain) for the were-you-right calibration score. Nothing external.
CREATE TABLE IF NOT EXISTS decisions (
    id            INTEGER PRIMARY KEY,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    entity_id     INTEGER REFERENCES entities(id) ON DELETE SET NULL,
    company       TEXT NOT NULL,           -- canonical name (survives entity churn)
    decision      TEXT NOT NULL,           -- pass | invest | follow | diligence | track
    rationale     TEXT,
    confidence    REAL,                    -- 0..1, the user's stated conviction
    source        TEXT NOT NULL,           -- claude | inferred | manual
    outcome       TEXT,                    -- NULL until reviewed
    outcome_date  TEXT,
    was_right     INTEGER,                 -- NULL | 0 | 1, scored at calibration
    outcome_source TEXT,                   -- harmonic | affinity | manual
    review_count  INTEGER NOT NULL DEFAULT 0,
    schema_v      INTEGER NOT NULL DEFAULT 1,
    UNIQUE(company, decision, created_at)
);
CREATE INDEX IF NOT EXISTS idx_decisions_company ON decisions(company);
CREATE INDEX IF NOT EXISTS idx_decisions_outcome ON decisions(outcome);
CREATE INDEX IF NOT EXISTS idx_decisions_created ON decisions(created_at);

-- Relationship intelligence Phase B: "who owes you a reply." METADATA ONLY — contact
-- handle, direction, timestamp, count. NO message bodies are ever stored. Written only
-- by the read-only enrich/comms.py ingest, and ONLY when Settings.comms_radar is on (off
-- by default → chat.db/Mail/Contacts are never read). The brain proposes, never sends.
CREATE TABLE IF NOT EXISTS contacts (
    contact_key  TEXT PRIMARY KEY,        -- normalized phone (last-10 digits) | lowercased email
    kind         TEXT NOT NULL,           -- phone | email
    display_name TEXT,                    -- from macOS Contacts (NULL if unresolved)
    entity_id    INTEGER REFERENCES entities(id) ON DELETE SET NULL,
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS comms (
    contact_key TEXT NOT NULL,
    channel     TEXT NOT NULL,            -- imessage | email
    direction   TEXT NOT NULL,            -- in | out
    last_ts     TEXT,                     -- ISO-8601 Z of the most recent message this way
    msg_count   INTEGER NOT NULL DEFAULT 0,
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    PRIMARY KEY (contact_key, channel, direction)
);
CREATE INDEX IF NOT EXISTS idx_comms_contact ON comms(contact_key);

-- ---------------------------------------------------------------------------
-- Driving-style capture (the `drive/` spine): candidate operating heuristics /
-- procedures mined from how the user actually works, each GROUNDED in directly-measured
-- evidence. A parallel spine to `catches` on purpose: styles are durable, cross-session,
-- entity-less, never expire, and are graded by an explicit human accept/reject (not a
-- 6h auto-expiry). The user is the sole grader — nothing here reaches status='accepted'
-- except via the grade_style MCP tool. No composite "style score" is ever stored; the
-- evidence axes are kept raw and separate.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS style_catches (
    style_id      TEXT PRIMARY KEY,        -- uuidv4
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    signature     TEXT NOT NULL UNIQUE,    -- machine dedup key, e.g. "style:reproduce-before-fix"
    kind          TEXT NOT NULL,           -- style | procedure
    principle     TEXT,                    -- machine-generated label (NOT the final prose)
    source        TEXT NOT NULL,           -- detector | what_works | usual_behavior | prompt_motif | distill
    -- MEASURED evidence, each axis raw + separate (NO composite score):
    frequency     INTEGER NOT NULL DEFAULT 0,   -- # applicable sessions the pattern occurred in
    applicable_n  INTEGER NOT NULL DEFAULT 0,   -- # sessions where the pattern COULD apply (denominator)
    effectiveness REAL,                          -- measured outcome rate / lift; NULL if n/a
    consistency   REAL,                          -- frequency / applicable_n; NULL if n/a
    evidence      TEXT NOT NULL,            -- JSON {metrics:{...}, instances:[{session_id, evidence}], note}
    provenance    TEXT NOT NULL,            -- JSON [session_id, ...]
    status        TEXT NOT NULL DEFAULT 'proposed',  -- proposed | accepted | rejected
    detector_v    INTEGER NOT NULL DEFAULT 1,
    schema_v      INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_style_catches_status ON style_catches(status);

-- Append-only GOLD SET: the user's accept/reject verdicts. The ONLY writer is grade_style
-- (interactive, human). This is the supervised signal the Phase-3 style-reward-model learns
-- the user's grading function from — never autonomous scoring.
CREATE TABLE IF NOT EXISTS style_grades (
    id         INTEGER PRIMARY KEY,
    style_id   TEXT NOT NULL REFERENCES style_catches(style_id) ON DELETE CASCADE,
    signature  TEXT NOT NULL,
    verdict    TEXT NOT NULL,             -- accept | reject
    note       TEXT,                      -- WHY (esp. on reject — the strong training signal)
    ranked_at  REAL,                      -- the rank score shown at grade time (for calibration)
    ts         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_style_grades_style ON style_grades(style_id);

-- ---------------------------------------------------------------------------
-- Judgment corpus (the `judgment/` spine): the user's judgment at DECISION POINTS —
-- the moments his input changed a session's trajectory in a way the AI's default
-- wouldn't have: a correction/steer, a taste/slop call, a prompting-structure choice,
-- or the rarest+richest, a redline/REBUILD (scrap the local-optimum structure to go
-- far further). This is the reviewable "how the user thinks" asset. Capture-only in this
-- phase — nothing autonomous acts on a judgment. in_moment rows are high-trust (the
-- interactive session understood the moment); mined rows are candidates.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS judgments (
    id          INTEGER PRIMARY KEY,
    ts          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    session_id  TEXT,                     -- Claude Code session it came from (dedup + review)
    project     TEXT,                     -- basename of cwd, if known
    kind        TEXT NOT NULL,            -- correction | taste | structure | rebuild
    context     TEXT,                     -- what the AI was doing/proposing (the "before" / situation)
    steer       TEXT NOT NULL,            -- the user's intervention / the chosen direction (the signal)
    "change"    TEXT,                     -- the trajectory delta (the "after")
    rejected    TEXT,                     -- Track A: the approach the user steered AWAY from
    why         TEXT,                     -- Track A: his reasoning (the gold)
    status      TEXT NOT NULL DEFAULT 'drafted',    -- drafted | certified | discarded (Track A)
    certified_at TEXT,
    provenance  TEXT NOT NULL DEFAULT 'in_moment',  -- in_moment | mined | drafted (structured capture)
    confidence  REAL NOT NULL DEFAULT 1.0,
    tags        TEXT,                     -- JSON array (optional)
    dedup_key   TEXT UNIQUE,              -- prevents double-capture (in_moment vs mined of same moment)
    schema_v    INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_judgments_kind    ON judgments(kind);
CREATE INDEX IF NOT EXISTS idx_judgments_session ON judgments(session_id);
CREATE INDEX IF NOT EXISTS idx_judgments_ts      ON judgments(ts);
-- NOTE: idx_judgments_status is created in db._migrate (after the status column is added), so
-- this script never references `status` on a pre-migration table.

-- Plan-gold: the user's accept/reject verdicts on ORCHESTRATION PLANS (the /plan flow). Append-only,
-- latest-verdict-per-plan wins. Feeds the (deferred) calibrated plan-scorer. store/plans.py mirrors
-- this DDL as an idempotent ensure(), so it self-heals on DBs predating this block.
CREATE TABLE IF NOT EXISTS plan_verdicts (
    id          INTEGER PRIMARY KEY,
    ts          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    plan_id     TEXT NOT NULL,            -- exact content hash of (task, plan_text); NOT unique (append-only)
    task        TEXT NOT NULL,
    plan_text   TEXT NOT NULL,
    topology    TEXT NOT NULL,            -- JSON {fan_out_width, depth, parallel_ratio, verify_gates, speculative_branches, task_count}
    verdict     TEXT NOT NULL,            -- accept | reject (the user's oracle grade)
    note        TEXT,                     -- WHY (esp. on reject)
    schema_v    INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_plan_verdicts_plan ON plan_verdicts(plan_id);
CREATE INDEX IF NOT EXISTS idx_plan_verdicts_ts   ON plan_verdicts(ts);

-- Next-Drive corpus: the user's judgment history as (situation → next-drive) decision episodes, mined from
-- transcripts. source='claude' (high-fidelity, authoritative) | 'qwen' (local upkeep). store/episodes.py
-- mirrors this DDL as an idempotent ensure(); dedup_key prevents doubling a decision point.
CREATE TABLE IF NOT EXISTS drive_episodes (
    id            INTEGER PRIMARY KEY,
    ts            TEXT,
    session_id    TEXT,
    situation     TEXT,
    prior_action  TEXT,
    user_action   TEXT NOT NULL,            -- the user's VERBATIM next prompt (the ground truth / label)
    action_class  TEXT,
    principle     TEXT,                     -- INFERRED, flagged (never asserted as fact)
    flagged       INTEGER NOT NULL DEFAULT 0, -- did the prior turn fire the redline gate (⚠)? (Stage 2b)
    source        TEXT NOT NULL DEFAULT 'qwen',
    dedup_key     TEXT UNIQUE,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    schema_v      INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_drive_episodes_session ON drive_episodes(session_id);
CREATE INDEX IF NOT EXISTS idx_drive_episodes_class   ON drive_episodes(action_class);
CREATE INDEX IF NOT EXISTS idx_drive_episodes_source  ON drive_episodes(source);

-- Friction candidates: repeated automatable frictions the observer detected in the user's build work
-- (the opportunity-detector at the notice+ask rung). want_it verdict routes to /plan. store/friction.py
-- mirrors this DDL as an idempotent ensure().
CREATE TABLE IF NOT EXISTS friction_candidates (
    id            INTEGER PRIMARY KEY,
    ts            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    signature     TEXT NOT NULL UNIQUE,
    kind          TEXT NOT NULL,            -- command_seq | prompt_intent
    pattern_text  TEXT NOT NULL,
    count         INTEGER NOT NULL DEFAULT 0,
    score         REAL NOT NULL DEFAULT 0,   -- honest rank key: count × automatability
    est_minutes   REAL NOT NULL DEFAULT 0,   -- ROUGH heuristic estimate only (a hint, not measured data)
    example       TEXT,
    suggested_fix TEXT,
    verdict       TEXT,                     -- want_it | no (the user's oracle; NULL = un-reviewed)
    note          TEXT,
    verdict_at    TEXT,
    schema_v      INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_friction_verdict ON friction_candidates(verdict);

-- Egress ledger: every time Claude pulls context via an MCP tool.
CREATE TABLE IF NOT EXISTS mcp_audit (
    id      INTEGER PRIMARY KEY,
    ts      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    tool    TEXT NOT NULL,
    summary TEXT
);
CREATE INDEX IF NOT EXISTS idx_mcp_audit_ts ON mcp_audit(ts);

-- Autonomy ledger: every INTERNAL catch action the twin took on its own (auto-prioritize
-- / pre-stage / auto-dismiss), with the prior value as a reversible undo handle. Never
-- records an external write — by construction the brain makes none.
CREATE TABLE IF NOT EXISTS autonomy_log (
    id         INTEGER PRIMARY KEY,
    ts         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    rung       INTEGER NOT NULL,
    catch_id   TEXT,
    action     TEXT NOT NULL,        -- prioritize | prestage | dismiss
    reason     TEXT,
    prev_value TEXT,                 -- prior status/relevance → the undo handle
    undone     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_autonomy_log_ts ON autonomy_log(ts);
