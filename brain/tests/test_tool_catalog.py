"""The tool catalog — the artifact a tool-scout reads before anything else runs.

The two properties that matter most are negative: it must NOT ship as a snapshot (a colleague's
installed tools are not the user's, and recommending a tool they don't have is worse than recommending
nothing), and it must NOT put the long tail in the core (rendering all 567 installed tools costs ~31k
tokens, paid on every single prompt).
"""

import re

from ambient.engine import tool_catalog as tc


def _tool(root, kind, name, desc, plugin=None, body="body\n"):
    """Write a realistic tool file into a fake Claude config dir."""
    if plugin:
        base = root / "plugins" / "cache" / "mkt" / plugin / "1.0.0"
    else:
        base = root
    if kind == "skill":
        p = base / "skills" / name / "SKILL.md"
    else:
        p = base / (kind + "s") / f"{name}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"---\nname: {name}\ndescription: {desc}\n---\n{body}")
    return p


# --------------------------------------------------------------------- it reads the local machine

def test_build_reads_the_given_config_dir_not_a_snapshot(tmp_path):
    """THE load-bearing property. Same code, different machine, different answer."""
    a, b = tmp_path / "a", tmp_path / "b"
    _tool(a, "skill", "alpha-only", "A skill that exists only on machine A.")
    _tool(b, "skill", "beta-only", "A skill that exists only on machine B.")
    names_a = {r["name"] for r in tc.build(config_dir=a, home=tmp_path, include_builtins=False)}
    names_b = {r["name"] for r in tc.build(config_dir=b, home=tmp_path, include_builtins=False)}
    assert "alpha-only" in names_a and "alpha-only" not in names_b
    assert "beta-only" in names_b and "beta-only" not in names_a
    assert tc.fingerprint(tc.build(config_dir=a, home=tmp_path, include_builtins=False)) != \
           tc.fingerprint(tc.build(config_dir=b, home=tmp_path, include_builtins=False))


def test_empty_machine_yields_an_empty_catalog_not_a_crash(tmp_path):
    assert tc.build(config_dir=tmp_path / "nope", home=tmp_path, include_builtins=False) == []


# --------------------------------------------------------------------- dedup

def test_newest_cached_plugin_version_wins(tmp_path):
    """`plugins/cache` keeps every installed VERSION. A naive walk counted 1,022 skills where the
    deduped answer is 328 — and recommending a tool from a superseded version is a real failure."""
    old = tmp_path / "plugins" / "cache" / "mkt" / "p" / "1.0.0" / "skills" / "dup" / "SKILL.md"
    new = tmp_path / "plugins" / "cache" / "mkt" / "p" / "2.0.0" / "skills" / "dup" / "SKILL.md"
    for path, desc in ((old, "OLD version description."), (new, "NEW version description.")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\nname: dup\ndescription: {desc}\n---\n")
    import os
    os.utime(new, (2_000_000_000, 2_000_000_000))     # make NEW unambiguously newer
    os.utime(old, (1_000_000_000, 1_000_000_000))
    rows = [r for r in tc.build(config_dir=tmp_path, home=tmp_path) if r["name"] == "dup"]
    assert len(rows) == 1
    assert "NEW" in rows[0]["description"]


def test_a_tool_with_no_description_is_unrecommendable_and_dropped(tmp_path):
    p = tmp_path / "skills" / "nodesc" / "SKILL.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("---\nname: nodesc\n---\nbody\n")
    assert not [r for r in tc.build(config_dir=tmp_path, home=tmp_path) if r["name"] == "nodesc"]


def test_a_file_with_no_frontmatter_is_ignored(tmp_path):
    p = tmp_path / "skills" / "plain" / "SKILL.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("# just a heading, no frontmatter\n")
    assert tc.build(config_dir=tmp_path, home=tmp_path, include_builtins=False) == []


# --------------------------------------------------------------------- core vs long tail

def test_an_oversized_plugin_is_pushed_out_of_core(tmp_path):
    """Measured: `ecc` ships 894 skills and was 466 of 567 rows — 82% of the catalog, none of it
    relevant. It must stay reachable via the index but out of what the scout reads every prompt."""
    for i in range(tc.CORE_MAX_PER_PLUGIN + 5):
        _tool(tmp_path, "skill", f"bulk-{i}", f"Bulk reference skill number {i}.", plugin="huge")
    _tool(tmp_path, "skill", "handy", "A small plugin's useful skill.", plugin="small")
    _tool(tmp_path, "command", "mine", "A personal command.")

    rows = tc.build(config_dir=tmp_path, home=tmp_path)
    core = tc.core(rows)
    core_names = {r["name"] for r in core}

    assert "handy" in core_names and "mine" in core_names
    assert not any(n.startswith("bulk-") for n in core_names), "long tail leaked into core"
    assert any(r["name"] == "bulk-0" for r in rows), "long tail must still be INDEXED"
    assert len(core) < len(rows)


def test_core_is_dramatically_cheaper_than_the_full_catalog(tmp_path):
    for i in range(tc.CORE_MAX_PER_PLUGIN + 40):
        _tool(tmp_path, "skill", f"bulk-{i}",
              "A long reference description " * 6, plugin="huge")
    _tool(tmp_path, "skill", "handy", "A useful skill.", plugin="small")
    rows = tc.build(config_dir=tmp_path, home=tmp_path)
    full = tc.render(rows, generated_at="t")
    small = tc.render(tc.core(rows), generated_at="t")
    assert len(small) * 5 < len(full), "core must be an order of magnitude cheaper, not marginally"


# --------------------------------------------------------------------- rendering / staleness

def test_header_carries_the_MACHINE_fingerprint_not_the_core_one(tmp_path):
    """Staleness means "the machine changed". A plugin install that only adds long-tail tools must
    still read as stale, so the header stamps the full fingerprint even though the body is core."""
    for i in range(tc.CORE_MAX_PER_PLUGIN + 3):
        _tool(tmp_path, "skill", f"bulk-{i}", f"Bulk {i}.", plugin="huge")
    _tool(tmp_path, "skill", "handy", "Useful.", plugin="small")
    rows = tc.build(config_dir=tmp_path, home=tmp_path)
    md = tc.render(tc.core(rows), generated_at="t", machine_fp=tc.fingerprint(rows))
    stamped = re.search(r"fingerprint `([0-9a-f]+)`", md).group(1)
    assert stamped == tc.fingerprint(rows)
    assert stamped != tc.fingerprint(tc.core(rows))


def test_fingerprint_changes_when_a_tool_appears_or_is_renamed(tmp_path):
    _tool(tmp_path, "skill", "one", "First.")
    fp1 = tc.fingerprint(tc.build(config_dir=tmp_path, home=tmp_path))
    _tool(tmp_path, "skill", "two", "Second.")
    fp2 = tc.fingerprint(tc.build(config_dir=tmp_path, home=tmp_path))
    assert fp1 != fp2


def test_fingerprint_ignores_a_description_edit(tmp_path):
    """Shape, not content — otherwise every wording tweak upstream reads as a stale catalog."""
    p = _tool(tmp_path, "skill", "one", "First.")
    fp1 = tc.fingerprint(tc.build(config_dir=tmp_path, home=tmp_path))
    p.write_text("---\nname: one\ndescription: Reworded entirely.\n---\n")
    assert tc.fingerprint(tc.build(config_dir=tmp_path, home=tmp_path)) == fp1


def test_render_states_invocation_once_per_kind(tmp_path):
    """567 repeated "invoke:" lines was a third of the rendered size, and invocation is uniform per
    kind — so it belongs in the group header, not on every row."""
    _tool(tmp_path, "command", "cmd-a", "A command.")
    _tool(tmp_path, "command", "cmd-b", "Another command.")
    md = tc.render(tc.build(config_dir=tmp_path, home=tmp_path), generated_at="t")
    assert md.count("slash command") == 1
    assert "invoke:" not in md


def test_render_truncates_a_runaway_description(tmp_path):
    _tool(tmp_path, "skill", "verbose", "x" * 500)
    md = tc.render(tc.build(config_dir=tmp_path, home=tmp_path), generated_at="t")
    assert "…" in md
    assert "x" * 200 not in md


def test_index_is_greppable_one_line_per_tool(tmp_path):
    _tool(tmp_path, "skill", "findme", "A distinctive haystack needle.", plugin="huge")
    idx = tc.render_index(tc.build(config_dir=tmp_path, home=tmp_path, include_builtins=False))
    hits = [l for l in idx.splitlines() if l.startswith("skill\t")]
    assert len(hits) == 1
    assert "findme" in hits[0] and "needle" in hits[0]
    assert len(hits[0].splitlines()) == 1


# --------------------------------------------------------------------- cost tiers

def test_heavy_tools_are_labelled_heavy(tmp_path):
    """The scout must not spend an afternoon of compute on a typo fix, so it needs the cost."""
    _tool(tmp_path, "command", "flower", "Open concurrent petals on one goal.")
    _tool(tmp_path, "skill", "context7-docs", "Look up current library docs.")
    rows = {r["name"]: r for r in tc.build(config_dir=tmp_path, home=tmp_path)}
    assert rows["flower"]["cost"] == tc.COST_HEAVY
    assert rows["context7-docs"]["cost"] == tc.COST_LIGHT


def test_every_agent_is_at_least_medium(tmp_path):
    _tool(tmp_path, "agent", "some-agent", "Does a thing in a subagent.")
    row = [r for r in tc.build(config_dir=tmp_path, home=tmp_path) if r["kind"] == "agent"][0]
    assert row["cost"] in (tc.COST_MEDIUM, tc.COST_HEAVY)


def test_mcp_servers_are_catalogued_from_config(tmp_path):
    (tmp_path / ".claude.json").write_text(
        '{"mcpServers": {"widgets": {"type": "stdio", "command": "x"}}}')
    rows = tc.build(config_dir=tmp_path / ".claude", home=tmp_path)
    mcp = [r for r in rows if r["kind"] == "mcp"]
    assert [r["name"] for r in mcp] == ["widgets"]
    assert "mcp__widgets__" in mcp[0]["invocation"]


def test_malformed_mcp_config_is_survived(tmp_path):
    (tmp_path / ".claude.json").write_text("{ not json at all")
    assert tc.build(config_dir=tmp_path / ".claude", home=tmp_path,
                    include_builtins=False) == []


# --------------------------------------------------------------------- built-ins and symlinks

def test_builtin_skills_are_present_even_on_a_bare_machine(tmp_path):
    """`dataviz` and `artifact-design` ship INSIDE Claude Code and exist nowhere on disk. A validation
    run had to answer a chart-variants request with a second-best pick because the catalog hid
    `dataviz` — so a filesystem walk alone is not enough."""
    names = {r["name"] for r in tc.build(config_dir=tmp_path / "none", home=tmp_path)}
    assert {"dataviz", "artifact-design"} <= names


def test_a_real_file_overrides_a_builtin_of_the_same_name(tmp_path):
    _tool(tmp_path, "skill", "dataviz", "A locally installed override of the built-in.")
    rows = [r for r in tc.build(config_dir=tmp_path, home=tmp_path) if r["name"] == "dataviz"]
    assert len(rows) == 1 and "locally installed" in rows[0]["description"]


def test_symlinked_skill_dirs_are_followed(tmp_path):
    """`npx skills add` installs by SYMLINK — ~/.claude/skills/hallmark -> ~/.agents/skills/hallmark.
    Path.glob("**/...") does not traverse those, which silently hid an entire install channel:
    hallmark, find-skills, composio-cli and ego-browser were all absent while plainly in `ls`."""
    real = tmp_path / "elsewhere" / "linked-skill"
    real.mkdir(parents=True)
    (real / "SKILL.md").write_text("---\nname: linked-skill\ndescription: Installed via symlink.\n---\n")
    cfg = tmp_path / "cfg"
    (cfg / "skills").mkdir(parents=True)
    (cfg / "skills" / "linked-skill").symlink_to(real, target_is_directory=True)
    names = {r["name"] for r in tc.build(config_dir=cfg, home=tmp_path, include_builtins=False)}
    assert "linked-skill" in names


def test_a_symlink_loop_terminates(tmp_path):
    """followlinks=True makes cycles possible; the walk dedupes by resolved path."""
    cfg = tmp_path / "cfg"
    (cfg / "skills").mkdir(parents=True)
    _tool(cfg, "skill", "real-one", "A real skill.")
    (cfg / "skills" / "loop").symlink_to(cfg / "skills", target_is_directory=True)
    names = {r["name"] for r in tc.build(config_dir=cfg, home=tmp_path, include_builtins=False)}
    assert "real-one" in names


def test_unknown_mcp_server_says_how_to_discover_it(tmp_path):
    """A bare "MCP server (stdio)" row is unmatchable — a scout cannot tell terradev from obsidian."""
    (tmp_path / ".claude.json").write_text('{"mcpServers": {"mystery": {"command": "x"}}}')
    row = [r for r in tc.build(config_dir=tmp_path / ".claude", home=tmp_path)
           if r["name"] == "mystery"][0]
    assert "ToolSearch" in row["description"]


def test_known_mcp_servers_get_a_real_gist(tmp_path):
    (tmp_path / ".claude.json").write_text('{"mcpServers": {"code-review-graph": {"command": "x"}}}')
    row = [r for r in tc.build(config_dir=tmp_path / ".claude", home=tmp_path)
           if r["name"] == "code-review-graph"][0]
    assert "graph" in row["description"].lower() and "MCP server (" not in row["description"]
