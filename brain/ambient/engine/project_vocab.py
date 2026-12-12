"""The user's project nouns, mined from his own repos — the lexicon a regex could never contain.

WHY: the router stalled at 79% on unseen prompts, and the residue is almost entirely `heavy` asks
landing in `plain`. Every one names a thing to build, and the thing is a domain noun:

    "Do C3: prove the dot product in our own STARK"
    "build the voice-source backfill then the retrieval layer"
    "hit the tune owed reply and then the config drift watch"
    "Lets clean up dwell and the other stuff right now"

No hand-written pattern knows `C3`, `dwell`, `backfill` or `the config drift watch` are code. But his
repos do — those are module names, file stems and symbols sitting on disk. So mine them.

TWO TIERS, and the plan for this file originally had only one, which would have failed.

The obvious filter is "reject anything in /usr/share/dict/words", so ordinary words like `budget`,
`behavior`, `learn` and `code` — all real module names — cannot fire on prose. That part is right and
necessary: admitting them would fire `heavy` on any sentence containing "code", and `plain` precision is
already only 51/73.

But measured against the actual failing prompts, that same filter rejects **`dwell`, `backfill`,
`autopilot`, `cascade`** — the very nouns this module exists to catch. A one-tier filter throws out the
babies with the bathwater.

So:

  STRONG  distinctive on its own — multi-token (`voice-source backfill`), underscored/hyphenated
          (`action_autonomy`), an ALLCAPS acronym (`STARK`), a dotted filename (`db.py`), or simply not
          an English word (`sqlcipher`, `jsonl`). These count as a code noun unconditionally.

  WEAK    a single ordinary English word that IS an identifier in his repos (`dwell`, `budget`,
          `cascade`). Counts ONLY when a build verb is also present — "clean up dwell" is a code ask;
          "the budget for the trip" is not. Context does the work the word cannot.

Generated, never shipped as a snapshot — same contract as `engine/tool_catalog`. A colleague's project
nouns are not the user's, and a checked-in vocabulary would confidently misfire on their prose.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any, Iterable

HOME = Path.home()

#: Repos worth mining. `store/code_projects` is the live list; these are the fallback for a machine
#: with no history yet, and the ones that dominate his prompts.
DEFAULT_REPOS = tuple(r for r in __import__("os").environ.get("AMBIENT_VOCAB_REPOS", "ambient").split(",") if r)

#: The system word list. Absent on some machines — then every single-token term is treated as WEAK,
#: which is the safe direction (weak terms need a build verb, so they cannot fire on prose alone).
_WORDS = Path("/usr/share/dict/words")

_IDENT = re.compile(r"^[a-z][a-z0-9]*(?:[_-][a-z0-9]+)+$", re.I)      # snake_case / kebab-case
_ACRONYM = re.compile(r"^[A-Z][A-Z0-9]{1,7}$")                        # STARK, LoRA-ish, C3
_DOTTED = re.compile(r"^[\w-]+\.[a-z]{1,5}$", re.I)                   # db.py, hooks.json
_DEF = re.compile(r"^\s*(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)", re.M)
_HEADING = re.compile(r"^#{1,3}\s+(.{3,60})$", re.M)

#: Never admit these even when they appear as identifiers — they are structural to every codebase and
#: would fire on any technical sentence.
_NEVER = {"main", "test", "tests", "init", "setup", "utils", "util", "common", "core", "base", "app",
          "src", "lib", "api", "config", "data", "types", "index", "run", "cli", "server", "client",
          "models", "schema", "helpers", "constants", "errors", "logging", "readme", "license",
          # DESTINATIONS, not artifacts. These get mined from repo names and READMEs, and admitting them
          # re-created a bug fixed hours earlier: "ship and push everything to github" routed `heavy`
          # again, because pushing TO somewhere produces nothing a reviewer can judge. Caught by a test
          # on the tuning set — the unseen-set tripwire missed it, which is why both are kept.
          "github", "gitlab", "monorepo", "repo", "repository", "origin", "remote", "branch", "vercel",
          "railway", "desktop", "downloads", "folder"}

#: VERBS ARE NOT PROJECT NOUNS. Mined `def ship()`, `def push()`, `def save()` land as weak terms — and
#: weak terms are licensed by "a build verb is present", where the term IS the build verb. The gate
#: becomes vacuous and "ship and push everything to github" routes heavy off its own verbs. Caught by a
#: tuning-set test after the unseen-set tripwire missed it.
#: Kept in sync with `_BUILD_VERBS` in deploy/route-hook.py by test_vocab_verbs_match_the_router — two
#: lists that must agree will not stay agreeing on their own, which this codebase learned the hard way.
_VERBS = {"fix", "add", "build", "write", "create", "update", "refactor", "implement", "remove",
          "delete", "wire", "rename", "ship", "change", "migrate", "harden", "replace", "port",
          "extend", "split", "merge", "generate", "produce", "draft", "export", "render", "assemble",
          "compile", "publish", "commit", "push", "save", "store", "close", "clean", "land", "deploy",
          "install", "hook"}

#: How many characters of a source file to scan for defs. Enough for the top-level surface without
#: reading megabytes; the router only needs names, not bodies.
_HEAD_BYTES = 20_000
_MAX_FILES_PER_REPO = 900


def _english() -> set[str]:
    try:
        return {w.strip().lower() for w in _WORDS.read_text(errors="replace").splitlines() if w.strip()}
    except OSError:
        return set()


def _repo_roots(home: Path, repos: Iterable[str] | None = None) -> list[Path]:
    out = []
    for rel in (repos if repos is not None else DEFAULT_REPOS):
        p = (home / rel) if not os.path.isabs(str(rel)) else Path(rel)
        if p.is_dir():
            out.append(p)
    return out


_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".claude", "dist", "build",
              "site-packages", ".mypy_cache", ".pytest_cache", "adapters", "worktrees"}


def _iter_source(root: Path) -> Iterable[Path]:
    n = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            if fn.endswith((".py", ".ts", ".tsx", ".js", ".swift", ".rs", ".go", ".sh", ".md")):
                yield Path(dirpath) / fn
                n += 1
                if n >= _MAX_FILES_PER_REPO:
                    return


def _terms_from(path: Path) -> Iterable[str]:
    """File stem, plus top-level def/class names, plus markdown headings."""
    stem = path.stem
    if stem and stem != "__init__":
        yield stem
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:_HEAD_BYTES]
    except OSError:
        return
    if path.suffix == ".md":
        for h in _HEADING.findall(head):
            # A heading is a phrase; keep the multi-word ones, which are inherently distinctive.
            t = re.sub(r"[^\w\s-]", "", h).strip()
            if 1 < len(t.split()) <= 4:
                yield t
        return
    for name in _DEF.findall(head):
        yield name


def classify_term(term: str, english: set[str]) -> str | None:
    """`strong` | `weak` | None. The whole safety story lives here."""
    t = (term or "").strip()
    if not t or len(t) < 3 or len(t) > 40:
        return None
    low = t.lower()
    if low in _NEVER or low in _VERBS:
        return None
    if " " in t:
        return "strong"                      # a multi-word phrase is not ambient prose
    if _ACRONYM.match(t) or _DOTTED.match(t):
        return "strong"
    if _IDENT.match(t):
        return "strong"                      # snake_case / kebab-case is unambiguously an identifier
    if not english:
        return "weak"                        # no word list -> assume ordinary, require a build verb
    return "weak" if low in english else "strong"


def build(home: str | os.PathLike[str] | None = None,
          repos: Iterable[str] | None = None) -> dict[str, list[str]]:
    """Walk the repos and return {"strong": [...], "weak": [...]}, each sorted and deduped."""
    home_p = Path(home) if home else HOME
    english = _english()
    strong: set[str] = set()
    weak: set[str] = set()
    for root in _repo_roots(home_p, repos):
        for f in _iter_source(root):
            for term in _terms_from(f):
                kind = classify_term(term, english)
                if kind == "strong":
                    strong.add(term.lower())
                elif kind == "weak":
                    weak.add(term.lower())
    # A term that is strong anywhere is strong everywhere — never demote.
    weak -= strong
    return {"strong": sorted(strong), "weak": sorted(weak)}


def fingerprint(vocab: dict[str, list[str]]) -> str:
    key = "\n".join(sorted(vocab.get("strong", []))) + "\n--\n" + "\n".join(sorted(vocab.get("weak", [])))
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def default_path(home: str | os.PathLike[str] | None = None) -> Path:
    try:
        from ambient import config
        return Path(config.paths().data_dir) / "PROJECT-VOCAB.json"
    except Exception:      # noqa: BLE001 — usable standalone
        return (Path(home) if home else HOME) / ".claude" / "PROJECT-VOCAB.json"


def load(path: str | os.PathLike[str] | None = None) -> dict[str, list[str]]:
    """Read the generated vocabulary. Empty on any failure — a missing vocabulary must degrade the
    router to its previous behaviour, never break it."""
    import json
    p = Path(path) if path else default_path()
    try:
        d = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        return {"strong": list(d.get("strong") or []), "weak": list(d.get("weak") or [])}
    except Exception:      # noqa: BLE001
        return {"strong": [], "weak": []}


def as_patterns(vocab: dict[str, list[str]]) -> tuple[Any, Any]:
    """(strong_re, weak_re) — compiled word-boundary alternations, or (None, None) when empty.

    Terms are escaped and length-sorted so a longer phrase wins over a shorter substring of it.
    """
    def _mk(terms: list[str]):
        terms = [t for t in terms if t]
        if not terms:
            return None
        alt = "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True))
        return re.compile(rf"\b({alt})\b", re.I)
    return _mk(vocab.get("strong", [])), _mk(vocab.get("weak", []))
