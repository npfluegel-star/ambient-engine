"""Runtime configuration and on-disk paths.

Single-user, local-first. All state lives under macOS Application Support.
Paths can be overridden via env (AMBIENT_DATA_DIR) for tests.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

# Apps where capture is suppressed by default (password managers, secure messaging).
DEFAULT_DENYLIST = [
    "com.1password.1password",
    "com.agilebits.onepassword",
    "com.apple.keychainaccess",
    "com.apple.Passwords",
    "com.lastpass.LastPass",
    "com.dashlane.Dashlane",
    "org.whispersystems.signal-desktop",
    "net.whatsapp.WhatsApp",
    "com.apple.MobileSMS",  # Messages
]

# Window-title keywords (case-insensitive substring) that suppress capture.
DEFAULT_SENSITIVE_KEYWORDS = [
    "bank", "chase", "wells fargo", "citibank", "capital one",
    "health", "medical", "patient", "prescription",
    "password", "passphrase", "ssn", "social security",
    "routing number", "account number", "1099", "w-2",
]

# Embedding dimension for nomic-embed-text (used by the sqlite-vec table).
EMBED_DIM = 768

# Localhost surface port the Swift menubar talks to.
SURFACE_HOST = "127.0.0.1"
SURFACE_PORT = 8765

# Ollama defaults (used from M4 on).
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
EMBED_MODEL = os.environ.get("AMBIENT_EMBED_MODEL", "nomic-embed-text")
# Tiered local reasoning models — accuracy is tiered by task importance, not one
# global model (the user's M3 Pro / 18GB can hold ONE big model resident at a time).
# SMALL = frequent, cheap classification (labels, entity proposals). BIG = important
# generation (CRM drafts, prompt rewrites), loaded on-demand and unloaded between
# bursts via keep_alive so it coexists with the always-on 3B twin. 32B is impractical
# on 18GB even on-demand — don't default to it.
REASON_MODEL_SMALL = os.environ.get("AMBIENT_REASON_MODEL_SMALL", "qwen2.5:7b")
REASON_MODEL_BIG = os.environ.get("AMBIENT_REASON_MODEL_BIG", "qwen2.5:14b")
# Back-compat alias (older call sites / AMBIENT_REASON_MODEL override) → small tier.
REASON_MODEL = os.environ.get("AMBIENT_REASON_MODEL", REASON_MODEL_SMALL)
# How long the big model stays resident after a call. The 14B costs ~147s to cold-load
# on an 18GB M3 Pro, so keeping it warm a few minutes lets a BURST (e.g. draining several
# proposals) pay that tax once instead of per-call; it still unloads after to free RAM.
REASON_BIG_KEEP_ALIVE = os.environ.get("AMBIENT_REASON_BIG_KEEP_ALIVE", "5m")
# How long the small (7B, ~4.6GB) tier stays resident after a call. It cold-loads in a
# few seconds, so unloading it ~60s after the last call reclaims ~4.6GB when Ambient goes
# idle (measured: +29% free RAM, ~3GB less swap on an 18GB M3 Pro) while staying warm
# through an active burst. Set to "5m"/"-1" to restore always-resident behavior.
REASON_SMALL_KEEP_ALIVE = os.environ.get("AMBIENT_REASON_SMALL_KEEP_ALIVE", "60s")
# Context windows per tier. KV-cache RAM scales with num_ctx, so the frequent small
# tier runs tight; the big tier (rare/async) gets more room. Smaller ctx = more RAM
# left for model weights (pairs with OLLAMA_KV_CACHE_TYPE + flash attention set on the
# daemon in deploy/setup-ollama.sh).
REASON_NUM_CTX_SMALL = int(os.environ.get("AMBIENT_REASON_NUM_CTX_SMALL", "2048"))
REASON_NUM_CTX_BIG = int(os.environ.get("AMBIENT_REASON_NUM_CTX_BIG", "8192"))

# Relationship radar identity config. OWNER_EMAILS = the user (never nudged about himself);
# INTERNAL_DOMAINS = teammates the radar ignores (it targets EXTERNAL relationships).
# Configure via env (comma-separated). Empty by default; self is usually the most-frequent attendee.
OWNER_EMAILS = [e.strip().lower() for e in os.environ.get(
    "AMBIENT_OWNER_EMAILS", ""
).split(",") if e.strip()]
INTERNAL_DOMAINS = [d.strip().lower() for d in os.environ.get(
    "AMBIENT_INTERNAL_DOMAINS", "").split(",") if d.strip()]
# The user's own phone numbers (last-10 digits), so the owed-reply radar never tells him to
# reply to himself. Verify on first dry-run. Comma-separated; matched on normalized last-10.
OWNER_PHONES = [p.strip() for p in os.environ.get("AMBIENT_OWNER_PHONES", "").split(",") if p.strip()]

# Memory ceilings (folded from edge-llm-kit) — the live-RAM tripwire in llm/memory.py
# uses these to REFUSE a big-tier load that would thrash the 18GB machine. OS_RESERVE
# covers the OS + the always-on ~2GB twin; EST_GB_BIG ≈ a 14B-4bit resident size.
TOTAL_RAM_GB = float(os.environ.get("AMBIENT_TOTAL_RAM_GB", "18"))
OS_RESERVE_GB = float(os.environ.get("AMBIENT_OS_RESERVE_GB", "3.5"))
MODEL_BUDGET_GB = float(os.environ.get("AMBIENT_MODEL_BUDGET_GB", "12"))
EST_GB_BIG = float(os.environ.get("AMBIENT_EST_GB_BIG", "5"))
EST_GB_SMALL = float(os.environ.get("AMBIENT_EST_GB_SMALL", "0.5"))

# The local "user-twin" LoRA, served by mlx_lm.server (OpenAI-compatible).
TWIN_HOST = os.environ.get("AMBIENT_TWIN_HOST", "http://127.0.0.1:8771")
TWIN_MODEL = os.environ.get("AMBIENT_TWIN_MODEL",
                            "mlx-community/Llama-3.2-3B-Instruct-4bit")


def context() -> str:
    """The active ISOLATION context (Pillar 1 of the real-world brace). Empty = the default (work-tenant/main)
    context, byte-identical to pre-context behavior. A non-empty value (e.g. 'personal-exp') isolates the data-dir
    AND the keychain namespace (see enrich.tokens), so an agent bound to one context literally cannot NAME another
    context's data or credentials. Segment is sanitized to a safe dir/service token."""
    raw = os.environ.get("AMBIENT_CONTEXT", "").strip().lower()
    return "".join(c for c in raw if c.isalnum() or c in "-_")[:40]


def _default_data_dir() -> Path:
    override = os.environ.get("AMBIENT_DATA_DIR")
    if override:
        return Path(override).expanduser()   # explicit override wins (tests, ops) — unchanged
    base = Path.home() / "Library" / "Application Support" / "Ambient"
    ctx = context()
    # DEFAULT context → the existing path, untouched. A NAMED context → an isolated subtree (own sqlite/config/authority).
    return base / "contexts" / ctx if ctx else base


@dataclass(frozen=True)
class Paths:
    """Resolved on-disk locations. The data dir is created with 0700 perms."""

    data_dir: Path

    @property
    def spool_dir(self) -> Path:
        return self.data_dir / "spool"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ambient.sqlite"

    @property
    def offset_path(self) -> Path:
        # Persisted ingest cursor: which spool file + byte offset we've consumed.
        return self.data_dir / "ingest-offset.json"

    @property
    def config_path(self) -> Path:
        # User-editable runtime config, shared by the agent + brain.
        return self.data_dir / "config.json"

    def ensure(self) -> "Paths":
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.spool_dir.mkdir(parents=True, exist_ok=True)
        # Tighten perms: owner-only. Defence-in-depth on top of FileVault.
        os.chmod(self.data_dir, 0o700)
        os.chmod(self.spool_dir, 0o700)
        return self


def paths() -> Paths:
    return Paths(_default_data_dir()).ensure()


# Lower bound for the dispatch sweep interval. A hand-edited (or otherwise
# out-of-range) config.json with interval <= 0 would make the brain loop's
# next_hermes deadline sit at/behind `now` forever — dispatch would fire EVERY
# tick, flushing the backlog to kanban with no review window. The CLI clamps on
# write (`--hermes-interval`), but load() must clamp too since the file is
# user-editable and read directly.
MIN_HERMES_INTERVAL = 10


def _atomic_write_json(path: Path, data) -> None:
    """Write JSON to `path` atomically via a PID-unique temp + rename.

    The temp name carries the writer's PID so two processes writing the SAME
    file concurrently (e.g. the brain loop tripping the breaker via update_field
    while the user runs `ambient config`) never share a temp path. A shared temp
    caused a torn write — and worse, one writer's `replace()` could raise
    FileNotFoundError after the other's `replace()` had already consumed the
    shared temp, crashing the caller. Clean the temp up if the write fails."""
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(path)  # atomic
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


@dataclass
class Settings:
    """Runtime config shared by the agent + brain (config.json)."""

    paused: bool = False
    denylist_bundles: list[str] = field(
        default_factory=lambda: list(DEFAULT_DENYLIST))
    redaction: bool = True
    redact_pii: bool = True
    capture_mode: str = "denylist"  # "denylist" | "allowlist"
    allowlist_bundles: list[str] = field(default_factory=list)
    sensitive_title_keywords: list[str] = field(
        default_factory=lambda: list(DEFAULT_SENSITIVE_KEYWORDS))
    text_retention_days: int = 30
    event_retention_days: int = 180
    sync_enabled: bool = False
    sync_url: str = ""
    # Autonomy ladder: the twin may auto-perform low-risk INTERNAL catch actions only up
    # to `autonomy_ceiling` (0 = propose-only, the safe default), and only when enabled.
    # The effective rung is min(earned trust, ceiling). NEVER affects external writes.
    autonomy_enabled: bool = False
    autonomy_ceiling: int = 0
    # Relationship radar (people cadence from calendar attendees) — ships OFF; the brain
    # only proposes catches, never writes/sends. Flip on after reviewing a read-only dry-run.
    relationship_radar: bool = False
    # Comms radar (who-owes-you-a-reply from iMessage/email metadata) — ships OFF; gates the
    # INGEST itself, so chat.db/Mail/Contacts are never read until the user opts in. Propose-only.
    comms_radar: bool = False

    # Hermes dispatch — route actionable catches to Hermes kanban for execution.
    # When enabled, catches with dispatchable triggers create kanban tasks that
    # Hermes dispatches to Claude Code (or another worker). Propose-only by default.
    hermes_dispatch: bool = False
    hermes_dispatch_interval: int = 60  # seconds between dispatch sweeps
    # The Flower F3: mine self-proposed goals (friction/ceiling/violations) into the approval inbox on a cadence.
    # Safe to leave ON — it only DEPOSITS candidates for the user to approve (approval is authority-token-gated); it adds
    # no autonomy. The inbox never filled before because propose_goals ran on no cadence.
    goal_proposer: bool = True
    goal_proposer_interval: int = 21600  # 6h between goal-mining sweeps

    # The Flower F2 (corrected re-bloom) — an AMBIENT fallback bloom decider for when no live Claude session is
    # deciding (unattended / daemon-only stretches). Sizes only the FRESHEST tail of a changed session with
    # engine.flower_trigger.should_bloom and, on bud/full, PROPOSES a goal_inbox candidate (source=
    # 'ambient_fallback') for the user to approve — deposit-only, never dispatches a swarm. Ships OFF: the in-SESSION
    # decision (bloom-hook.py) is the primary, proven decider [SUPERSEDED 2026-07-29: bloom-hook.py was registered in no settings file and has now been DELETED; deploy/route-hook.py absorbed the bloom directive]; this is a background safety net, opt-in.
    flower_fallback_bloom: bool = False
    flower_fallback_bloom_interval: int = 900  # 15m between fallback-bloom sweeps

    # Drive-extract on a cadence — mine NEW Claude Code transcripts into drive_episodes (the taste corpus). This is
    # what CLOSES THE STANDARD-GATE LOOP: `flagged` auto-derives from the ⚠…redline marker in the prior turn, so the
    # live gate's precision/recall (redline.gate_eval) only accrues once mining actually runs — and until now
    # `judgment.extract` had no daemon caller (manual CLI only), so the corpus went stale and the gate stayed
    # open-loop. Internal-only (writes episodes, adds NO autonomy). BUDGETED: a small per-tick file cap keeps qwen
    # enrichment bounded; incremental (known_keys dedup) so only new transcripts are touched. Fail-open.
    drive_extract: bool = True
    drive_extract_interval: int = 1800   # 30m between transcript-mining sweeps
    drive_extract_files: int = 8         # per-tick file budget (freshest N by mtime — where the live ⚠ fires are)

    @classmethod
    def load(cls, p: Paths | None = None) -> "Settings":
        p = p or paths()
        try:
            data = json.loads(p.config_path.read_text())
        except FileNotFoundError:
            s = cls()
            s.save(p)  # first run — materialise defaults so the file is user-editable
            return s
        except (json.JSONDecodeError, ValueError, OSError) as exc:
            # The config EXISTS but is momentarily unreadable (corrupt / mid-write race / IO
            # blip). Do NOT overwrite it with defaults — that would silently wipe paused +
            # radar settings. Use in-memory defaults just this once and leave the file alone
            # so it (or the next good read) recovers.
            import sys
            print(f"config: {p.config_path} unreadable ({exc}); using defaults WITHOUT "
                  "overwriting (file preserved)", file=sys.stderr)
            return cls()
        return cls(
            paused=bool(data.get("paused", False)),
            denylist_bundles=list(data.get("denylist_bundles") or DEFAULT_DENYLIST),
            redaction=bool(data.get("redaction", True)),
            redact_pii=bool(data.get("redact_pii", True)),
            capture_mode=str(data.get("capture_mode", "denylist")),
            allowlist_bundles=list(data.get("allowlist_bundles") or []),
            sensitive_title_keywords=list(
                data.get("sensitive_title_keywords") or DEFAULT_SENSITIVE_KEYWORDS),
            text_retention_days=int(data.get("text_retention_days", 30)),
            event_retention_days=int(data.get("event_retention_days", 180)),
            sync_enabled=bool(data.get("sync_enabled", False)),
            sync_url=str(data.get("sync_url", "")),
            autonomy_enabled=bool(data.get("autonomy_enabled", False)),
            autonomy_ceiling=int(data.get("autonomy_ceiling", 0)),
            relationship_radar=bool(data.get("relationship_radar", False)),
            comms_radar=bool(data.get("comms_radar", False)),
            hermes_dispatch=bool(data.get("hermes_dispatch", False)),
            hermes_dispatch_interval=max(
                MIN_HERMES_INTERVAL, int(data.get("hermes_dispatch_interval", 60))),
            goal_proposer=bool(data.get("goal_proposer", True)),
            goal_proposer_interval=max(3600, int(data.get("goal_proposer_interval", 21600))),
            flower_fallback_bloom=bool(data.get("flower_fallback_bloom", False)),
            flower_fallback_bloom_interval=max(
                60, int(data.get("flower_fallback_bloom_interval", 900))),
            drive_extract=bool(data.get("drive_extract", True)),
            drive_extract_interval=max(300, int(data.get("drive_extract_interval", 1800))),
            drive_extract_files=max(1, int(data.get("drive_extract_files", 8))),
        )

    def save(self, p: Paths | None = None) -> None:
        p = (p or paths()).ensure()
        _atomic_write_json(p.config_path, asdict(self))


def update_field(key: str, value, p: Paths | None = None) -> None:
    """Atomically set a SINGLE config field, preserving every other field on disk.

    P4: the brain loop's circuit breaker needs to flip `hermes_dispatch=False`
    without the load->mutate->save() round-trip, which serialises the WHOLE
    dataclass and would silently clobber any concurrent edit (e.g. a user's
    `--pause`, or a radar toggle) written between the loop's load and its save —
    a lost-update that could even revert the `paused` kill-switch. Read the file
    fresh, merge just this key, write atomically."""
    p = (p or paths()).ensure()
    try:
        data = json.loads(p.config_path.read_text())
        if not isinstance(data, dict):
            data = asdict(Settings())
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError):
        # Missing/corrupt: fall back to defaults so we still persist the change
        # rather than crashing the loop.
        data = asdict(Settings())
    data[key] = value
    _atomic_write_json(p.config_path, data)
