"""The tool catalog — what Claude Code can actually reach on THIS machine, right now.

WHY: the router answers "how big is this ask?" but has no idea what tools exist. Measured on
2026-07-29: **423 deduped skills / commands / agents installed, and 62% of the catalogued surface had
never been invoked once.** Forgetting a tool is the dominant failure — a `/plugin install` is one
command, a habit is not — and it costs the team more than it costs the user, because a colleague does not
even know the tool exists to forget it.

This module builds the artifact a `tool-scout` subagent reads before anything else runs.

TWO PROPERTIES THAT ARE NOT NEGOTIABLE:

1. **Generated, never shipped as a snapshot.** A colleague's installed set is not the user's. A checked-in
   catalog would confidently recommend tools they do not have, which is worse than recommending nothing.
   `build()` walks the local machine every time; `render()` stamps a fingerprint so staleness is visible.

2. **No model, no network, no key.** Pure filesystem walk + frontmatter parse. It has to run on a
   colleague's laptop with nothing installed but Claude Code, which is exactly why the earlier
   local-embeddings design was rejected.

Dedup note: a naive walk of `plugins/cache` counts 1,022 skills because every cached plugin *version*
is on disk. Keyed by (kind, name) with the newest mtime winning, that is 328. Recommending a tool from
a superseded plugin version is a real failure mode, not a cosmetic one.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Iterable

#: Frontmatter block at the top of a skill/command/agent markdown file.
_FM = re.compile(r"\A\s*---\s*\n(.*?)\n---", re.S)
_FIELD = re.compile(r"^(name|description|model|allowed-tools|tools):\s*(.+?)\s*$", re.M)

#: Only read the head of each file — frontmatter is always at the top, and some SKILL.md files are
#: thousands of lines (impeccable is 85, hallmark 558, loop-engineer 314).
_HEAD_BYTES = 4096

KINDS = ("skill", "command", "agent", "mcp")

#: A plugin contributing more than this many items is a LONG-TAIL reference library, not a working set.
#: Measured 2026-07-29: `ecc` ships 894 SKILL.md files (`laravel-security`, `homelab-vlan-segmentation`,
#: `bun-runtime`) and accounted for 466 of 567 catalog rows — 82%. Rendering all of it costs ~31k tokens,
#: which the scout would pay on EVERY prompt, and none of it is relevant to VC/deck/data work.
#: So the catalog is two-tier: a small CORE the scout always reads, and a greppable index it can search
#: when core genuinely misses. That is how a person uses a 900-item library too.
#:
#: Set to 20, not 60: at 60 the `vercel` plugin put 43 rows into core — 43% of everything the scout
#: reads on every prompt — and the usage audit measured vercel at 2 lifetime invocations with 36 dead
#: items. A plugin shipping more than ~20 tools is a library, not a working set. It stays fully
#: reachable through the index.
CORE_MAX_PER_PLUGIN = 20

#: Cost tiers. The scout MUST know that `/flower` opens N concurrent subagents while `context7` is a
#: single doc lookup — otherwise it will cheerfully recommend an afternoon of compute for a typo fix.
COST_HEAVY = "heavy"      # opens subagents / long loops / spends real money
COST_MEDIUM = "medium"    # one subagent, or a multi-step skill
COST_LIGHT = "light"      # in-context guidance, a lookup, a single tool call

_HEAVY_HINTS = ("flower", "cub-program", "cub-do", "cub-run", "autoloop", "loop-engineer",
                "subagent-driven-development", "dispatching-parallel-agents", "deep-research",
                "ultracode", "selfplay", "tournament")
_MEDIUM_HINTS = ("brainstorming", "writing-plans", "executing-plans", "code-review", "review",
                 "architect", "explorer", "audit", "test-driven-development", "feature-dev",
                 "systematic-debugging", "impeccable", "hallmark", "frontend-design")


def _cost_tier(name: str, kind: str) -> str:
    low = name.lower()
    if any(h in low for h in _HEAVY_HINTS):
        return COST_HEAVY
    if kind == "agent":
        return COST_MEDIUM          # every agent dispatch is at minimum one subagent
    if any(h in low for h in _MEDIUM_HINTS):
        return COST_MEDIUM
    return COST_LIGHT


def _frontmatter(path: Path) -> dict[str, str] | None:
    """Parse the leading YAML-ish frontmatter. Returns None when there is none (not a tool file)."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(_HEAD_BYTES)
    except OSError:
        return None
    m = _FM.match(head)
    if not m:
        return None
    return {k: v.strip().strip('"').strip("'") for k, v in _FIELD.findall(m.group(1))}


def _invocation(kind: str, name: str, plugin: str | None) -> str:
    """How a session actually reaches this thing. The scout is useless without the exact string."""
    if kind == "command":
        return f"/{name}"
    if kind == "skill":
        return f"Skill tool: {name}"
    if kind == "agent":
        return f"Agent tool: subagent_type={name!r}"
    if kind == "mcp":
        return f"MCP server {name!r} — call its mcp__{name}__* tools (ToolSearch first if deferred)"
    return name


#: Skills that ship INSIDE Claude Code and exist nowhere on disk. Without these the scout cannot know
#: they exist — and they are real: the usage audit measured `artifact-design` at 8 invocations and
#: `dataviz` at 1, and `dataviz` was the single best fit for a chart-variants request that the scout
#: had to answer with a second-best pick because the catalog hid it.
#: Kept deliberately short and only for things Claude Code provides itself.
BUILTIN_SKILLS = (
    ("dataviz", "Chart and palette system to apply before writing any charting code — use when "
                "producing charts, graphs or data visualisations."),
    ("artifact-design", "Design calibration to run before publishing a shareable artifact page — use "
                        "when building an HTML/markdown page for someone else to look at."),
    ("claude-api", "Current Claude model IDs, pricing and API reference — use instead of answering "
                   "about models or the API from memory."),
    ("claude-in-chrome", "Drive the user's real logged-in Chrome session — use for anything needing a "
                         "real browser with their existing logins."),
)


def _walk_md(base: Path) -> Iterable[Path]:
    """Every .md under `base`, FOLLOWING SYMLINKS.

    `Path.glob("**/…")` does not traverse symlinked directories, and `npx skills add` — the way most
    third-party skills get installed — creates exactly that: `~/.claude/skills/hallmark` is a symlink
    into `~/.agents/skills/hallmark`. That silently hid an entire install channel; `hallmark`,
    `find-skills`, `composio-cli` and `ego-browser` were all absent from the catalog while sitting
    plainly in `ls`. os.walk(followlinks=True) is the fix.
    """
    if not base.is_dir():
        return
    seen_dirs: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(base, followlinks=True):
        # Symlink loops are possible once followlinks is on; dedupe by resolved path.
        try:
            real = str(Path(dirpath).resolve())
        except OSError:
            continue
        if real in seen_dirs:
            dirnames[:] = []
            continue
        seen_dirs.add(real)
        for fn in filenames:
            if fn.endswith(".md"):
                yield Path(dirpath) / fn


def _iter_files(root: Path) -> Iterable[tuple[str, Path, str | None]]:
    """(kind, path, plugin_name) for every candidate tool file under a Claude config dir."""
    for kind, sub in (("skill", "skills"), ("command", "commands"), ("agent", "agents")):
        for p in _walk_md(root / sub):
            if kind == "skill" and p.name != "SKILL.md":
                continue          # a skill is a directory with a SKILL.md; loose .md files are docs
            yield kind, p, None

    cache = root / "plugins" / "cache"
    if cache.is_dir():
        for p in cache.rglob("SKILL.md"):
            yield "skill", p, _plugin_of(p, cache)
        for kind, glob in (("command", "commands/*.md"), ("agent", "agents/*.md")):
            for p in cache.rglob(glob):
                yield kind, p, _plugin_of(p, cache)


def _plugin_of(path: Path, cache_root: Path) -> str | None:
    """`plugins/cache/<marketplace>/<plugin>/<version>/...` -> the plugin name."""
    try:
        parts = path.relative_to(cache_root).parts
    except ValueError:
        return None
    return parts[1] if len(parts) > 2 else (parts[0] if parts else None)


#: MCP servers carry no description in config. These gists let the scout match on shape; anything not
#: listed gets an explicit "discover it with ToolSearch" instead of an unmatchable placeholder.
KNOWN_MCP = {
    "ambient": "Local personal-context engine: recall past work, dead-ends, style gaps, the redline "
               "floor and ceiling, the flower orchestration. Grounded in THIS user's history.",
    "code-review-graph": "Knowledge graph of a codebase: callers, dependents, impact radius, test "
                         "coverage, architecture overview. Cheaper than grepping for structure.",
    "obsidian": "Read and write the user's Obsidian vault — notes, ideas, meeting captures.",
    "terradev": "GPU/infra provisioning, training and serving stacks, cost quotes.",
    "connect-apps": "Composio: connect and act on external SaaS (email, calendar, CRM, docs) with "
                    "managed auth.",
    "claude-in-chrome": "Drive a real Chrome session the user is already logged into.",
}


def _mcp_servers(home: Path) -> list[dict[str, Any]]:
    """Configured MCP servers, from both the global config and a project .mcp.json."""
    out: dict[str, dict[str, Any]] = {}
    for cfg in (home / ".claude.json", home / ".mcp.json"):
        try:
            data = json.loads(cfg.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        for name, spec in (data.get("mcpServers") or {}).items():
            # An MCP config carries no capability description, so a bare "MCP server (stdio)" row is
            # unmatchable — a scout cannot tell `terradev` from `obsidian` from it. Give the ones we
            # recognise a real gist, and tell the scout how to discover the rest rather than guess.
            desc = spec.get("description") or KNOWN_MCP.get(name) or (
                "capabilities not described in config — call ToolSearch "
                f'("+{name}") to list its tools before recommending it')
            out[name] = {"kind": "mcp", "name": name, "description": desc,
                         "invocation": _invocation("mcp", name, None),
                         "cost": COST_LIGHT, "plugin": None, "mtime": 0.0}
    return list(out.values())


def build(config_dir: str | os.PathLike[str] | None = None,
          home: str | os.PathLike[str] | None = None,
          include_builtins: bool = True) -> list[dict[str, Any]]:
    """Walk the machine and return the deduped catalog, sorted by kind then name.

    `config_dir` / `home` are injectable so tests (and the "does it really read the local machine?"
    check) can point it at a fixture tree instead of the real one.

    `include_builtins` adds the skills Claude Code ships internally, which exist nowhere on disk and so
    cannot be discovered by walking. They are ALWAYS present on a real machine — pass False only when a
    test needs to assert on what the filesystem walk alone found.
    """
    home_p = Path(home) if home else Path.home()
    root = Path(config_dir) if config_dir else (home_p / ".claude")

    best: dict[tuple[str, str], dict[str, Any]] = {}
    for kind, path, plugin in _iter_files(root):
        fm = _frontmatter(path)
        if not fm:
            continue
        name = fm.get("name") or (path.parent.name if path.name == "SKILL.md" else path.stem)
        desc = fm.get("description")
        if not name or not desc:
            continue                       # a tool with no description is unrecommendable
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0
        key = (kind, name)
        prev = best.get(key)
        if prev is not None and prev["mtime"] >= mtime:
            continue                       # keep the newest cached version, drop superseded ones
        best[key] = {"kind": kind, "name": name, "description": " ".join(desc.split()),
                     "invocation": _invocation(kind, name, plugin),
                     "cost": _cost_tier(name, kind), "plugin": plugin, "mtime": mtime}

    for name, desc in (BUILTIN_SKILLS if include_builtins else ()):
        best.setdefault(("skill", name), {
            "kind": "skill", "name": name, "description": desc,
            "invocation": _invocation("skill", name, None), "cost": _cost_tier(name, "skill"),
            "plugin": None, "mtime": 0.0})

    rows = list(best.values()) + _mcp_servers(home_p)

    # Mark the long tail. Anything from an oversized plugin stays in the index but out of the core the
    # scout reads every time.
    from collections import Counter
    per_plugin = Counter(r["plugin"] for r in rows if r.get("plugin"))
    for r in rows:
        plug = r.get("plugin")
        r["core"] = not (plug and per_plugin[plug] > CORE_MAX_PER_PLUGIN)

    rows.sort(key=lambda r: (KINDS.index(r["kind"]) if r["kind"] in KINDS else 9, r["name"].lower()))
    return rows


def core(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The working set — what the scout reads on every dispatch."""
    return [r for r in rows if r.get("core")]


def fingerprint(rows: list[dict[str, Any]]) -> str:
    """Short hash of the catalog's SHAPE. Changes when a tool is added, removed or renamed — so a stale
    catalog is detectable without diffing the whole file."""
    key = "\n".join(f'{r["kind"]}:{r["name"]}' for r in rows)
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def render(rows: list[dict[str, Any]], *, generated_at: str, machine_fp: str | None = None) -> str:
    """The markdown the tool-scout reads. Grouped by kind, cost tier on every row.

    `machine_fp` is the fingerprint of the FULL catalog, not of `rows`. Staleness means "the machine
    changed", and a plugin install that only adds long-tail tools must still register as stale — so the
    header carries the whole machine's fingerprint even though the body is just the core.

    Deliberately terse: the scout loads this whole file, so every wasted word is paid on every
    dispatch. Descriptions are truncated — the scout needs enough to match, not the full text.
    """
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_kind.setdefault(r["kind"], []).append(r)

    label = {"skill": "Skills", "command": "Slash commands", "agent": "Agents",
             "mcp": "MCP servers"}
    out = [
        "# TOOL CATALOG",
        "",
        f"Generated {generated_at} · {len(rows)} core tools · fingerprint `{machine_fp or fingerprint(rows)}`",
        "",
        "**Generated from THIS machine.** Regenerate with `ambient tool-catalog` after installing or",
        "removing a plugin. If the fingerprint here does not match what `ambient tool-catalog --check`",
        "reports, the catalog is stale — refresh it rather than recommending from it, because",
        "recommending a tool the user does not have is worse than recommending nothing.",
        "",
        "Cost: **light** = in-context guidance or one lookup · **medium** = a subagent or multi-step",
        "skill · **heavy** = opens concurrent subagents or a long loop. Weigh cost against the ask.",
        "",
    ]
    for kind in KINDS:
        group = by_kind.get(kind) or []
        if not group:
            continue
        # Invocation is uniform per kind, so state it once for the group instead of once per row —
        # 567 repeated "invoke:" lines was a third of the rendered size.
        how = {"skill": "invoke with the Skill tool by name",
               "command": "type as a slash command, e.g. `/<name>`",
               "agent": "dispatch with the Agent tool, `subagent_type=<name>`",
               "mcp": "call its `mcp__<server>__*` tools (ToolSearch first if deferred)"}
        out += [f"## {label.get(kind, kind)} ({len(group)}) — {how.get(kind, '')}", ""]
        for r in group:
            desc = r["description"]
            if len(desc) > 110:
                desc = desc[:107].rstrip() + "…"
            out.append(f"- `{r['name']}` [{r['cost']}] {desc}")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def render_index(rows: list[dict[str, Any]]) -> str:
    """Every tool, one TSV line, for `grep`. The long tail lives here so the scout can reach a
    900-item reference library without paying for it on every prompt."""
    out = ["# kind\tname\tcost\tplugin\tdescription",
           "# grep this when the core catalog has nothing that fits. One line per tool.",
           f"# {len(rows)} tools · fingerprint {fingerprint(rows)}"]
    for r in rows:
        desc = " ".join(r["description"].split())[:160]
        out.append(f'{r["kind"]}\t{r["name"]}\t{r["cost"]}\t{r.get("plugin") or "-"}\t{desc}')
    return "\n".join(out) + "\n"


def index_path(home: str | os.PathLike[str] | None = None) -> Path:
    """Where the greppable long-tail index lives, beside the core catalog."""
    return default_path(home).with_name("TOOL-INDEX.tsv")


def default_path(home: str | os.PathLike[str] | None = None) -> Path:
    """Where the rendered catalog lives. Under the Ambient data dir so it is per-user and never in a
    repo — the same reasoning as the DB path."""
    try:
        from ambient import config
        return Path(config.paths().data_dir) / "TOOL-CATALOG.md"
    except Exception:      # noqa: BLE001 — usable standalone (the shipped plugin has no ambient pkg)
        base = Path(home) if home else Path.home()
        return base / ".claude" / "TOOL-CATALOG.md"
