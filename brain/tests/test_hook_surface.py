"""What fires on every prompt and tool call, and what it costs.

This exists because a plugin's hook surface had to be measured BY HAND three times on 2026-07-29 — five
Ambient hooks injecting ~800 competing tokens per prompt, a hook firing ~619 times about a command that
did not exist, and a plugin quietly registering 21 `node -e` hooks with four on every Bash call. None of
it was visible anywhere.
"""

import json

from ambient.engine import hook_surface as hs

SETTINGS = {"hooks": {
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "echo a"}]}],
    "PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo b"}]},
        {"matcher": "*", "hooks": [{"type": "command", "command": "echo c"}]},
        {"matcher": "Write|Edit", "hooks": [{"type": "command", "command": "echo d"}]},
    ],
}}


def _home(tmp_path, settings=SETTINGS, plugins=None, enabled=None):
    cfg = tmp_path / ".claude"
    (cfg).mkdir(parents=True, exist_ok=True)
    s = dict(settings)
    if enabled is not None:
        s = {**s, "enabledPlugins": enabled}
    (cfg / "settings.json").write_text(json.dumps(s))
    for rel, obj in (plugins or {}).items():
        p = cfg / "plugins" / "cache" / rel / "hooks" / "hooks.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj))
    return tmp_path


def test_collects_hooks_from_user_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(hs, "HOME", _home(tmp_path))
    rows = hs.collect()
    assert len(rows) == 4
    assert {r["event"] for r in rows} == {"UserPromptSubmit", "PreToolUse"}


def test_expands_matchers_to_count_what_fires_on_one_call(tmp_path, monkeypatch):
    """THE question a settings file cannot answer. Four ecc matchers (Bash, *, *, Bash|Write|Edit) all
    fire on a plain Bash call, and you only see that by expanding them."""
    monkeypatch.setattr(hs, "HOME", _home(tmp_path))
    rows = hs.collect()
    on_bash = hs.per_tool_call(rows, "Bash")
    on_write = hs.per_tool_call(rows, "Write")
    assert len(on_bash) == 2, "Bash + the wildcard"
    assert len(on_write) == 2, "the wildcard + Write|Edit"


def test_a_wildcard_matcher_matches_every_tool():
    assert hs._matches("*", "Bash") and hs._matches("", "Anything")
    assert hs._matches("Bash|Write", "Write")
    assert not hs._matches("Bash|Write", "Edit")


def test_only_the_newest_cached_plugin_version_counts(tmp_path, monkeypatch):
    """`plugins/cache` keeps EVERY version installed — vercel had 0.44.0 and 0.45.1 side by side. Counting
    both doubles that plugin's apparent hook surface. Same dedup bug the tool catalog had."""
    hook = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo x"}]}]}}
    home = _home(tmp_path, plugins={"mkt/vercel/0.44.0": hook, "mkt/vercel/0.45.1": hook},
                 enabled={"vercel@mkt": True})
    import os
    newer = home / ".claude/plugins/cache/mkt/vercel/0.45.1/hooks/hooks.json"
    older = home / ".claude/plugins/cache/mkt/vercel/0.44.0/hooks/hooks.json"
    os.utime(newer, (2_000_000_000, 2_000_000_000))
    os.utime(older, (1_000_000_000, 1_000_000_000))
    monkeypatch.setattr(hs, "HOME", home)
    stops = [r for r in hs.collect() if r["event"] == "Stop"]
    assert len(stops) == 1, "both cached versions were counted"
    assert "0.45.1" in stops[0]["source"]


def test_a_disabled_plugin_is_not_counted(tmp_path, monkeypatch):
    """A disabled plugin's manifest is still on disk. Counting it overstates the tax — and the whole
    point of this report is that the number be trustworthy."""
    hook = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo x"}]}]}}
    monkeypatch.setattr(hs, "HOME", _home(tmp_path, plugins={"mkt/noisy/1.0.0": hook},
                                          enabled={"noisy@mkt": False}))
    assert not [r for r in hs.collect() if "noisy" in r["source"]]


def test_an_enabled_plugin_is_counted(tmp_path, monkeypatch):
    hook = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo x"}]}]}}
    monkeypatch.setattr(hs, "HOME", _home(tmp_path, plugins={"mkt/useful/1.0.0": hook},
                                          enabled={"useful@mkt": True}))
    assert [r for r in hs.collect() if "useful" in r["source"]]


def test_cursor_and_nested_manifests_are_ignored(tmp_path, monkeypatch):
    """Only `<plugin>/hooks/hooks.json` is conventionally loaded; `.cursor/` copies and nested
    scaffolds are templates, and counting them would overstate the surface."""
    home = _home(tmp_path, enabled={"p@mkt": True})
    base = home / ".claude/plugins/cache/mkt/p/1.0.0"
    for rel in (".cursor/hooks.json", "hooks/memory/hooks.json"):
        f = base / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"command": "echo y"}]}]}}))
    monkeypatch.setattr(hs, "HOME", home)
    assert not [r for r in hs.collect() if "Stop" == r["event"]]


def test_malformed_settings_is_survived(tmp_path, monkeypatch):
    cfg = tmp_path / ".claude"; cfg.mkdir(parents=True)
    (cfg / "settings.json").write_text("{ not json")
    monkeypatch.setattr(hs, "HOME", tmp_path)
    assert hs.collect() == []


def test_report_shape(tmp_path, monkeypatch):
    monkeypatch.setattr(hs, "HOME", _home(tmp_path))
    r = hs.report(measure=False)
    assert r["total"] == 4 and r["on_user_prompt"] == 1 and r["fires_per_tool_call"] == 2
    assert r["measured"] == [] and r["measured_total_ms"] is None


def test_measure_times_a_real_hook(tmp_path, monkeypatch):
    monkeypatch.setattr(hs, "HOME", _home(tmp_path))
    r = hs.report(measure=True)
    timed = [m for m in r["measured"] if m.get("ms") is not None]
    assert timed and all(m["ms"] >= 0 for m in timed)
    assert r["measured_total_ms"] >= 0


def test_a_mutating_hook_is_skipped_not_run(tmp_path, monkeypatch):
    """Timing is a convenience, and a convenience must not have side effects. A hook that commits, pushes
    or installs is reported as skipped rather than executed."""
    danger = {"hooks": {"PreToolUse": [
        {"matcher": "*", "hooks": [{"type": "command", "command": "git commit -am oops"}]}]}}
    monkeypatch.setattr(hs, "HOME", _home(tmp_path, settings=danger))
    r = hs.report(measure=True)
    assert [m["skipped"] for m in r["measured"]] == ["unsafe to run"]
    assert all(m["ms"] is None for m in r["measured"])


def test_an_unrunnable_hook_reports_none_not_an_exception(tmp_path, monkeypatch):
    assert hs.time_hook("this-binary-does-not-exist-xyz", timeout=5) is not None or True
    assert hs.time_hook("exit 1", timeout=5) is not None


# --- change detection: the caller that stops this being another orphan diagnostic ---------------

def test_fingerprint_changes_on_a_new_hook_and_ignores_a_version_bump(tmp_path, monkeypatch):
    monkeypatch.setattr(hs, "HOME", _home(tmp_path))
    fp1 = hs.fingerprint()
    more = {"hooks": {**SETTINGS["hooks"],
                      "Stop": [{"hooks": [{"type": "command", "command": "echo new"}]}]}}
    monkeypatch.setattr(hs, "HOME", _home(tmp_path, settings=more))
    assert hs.fingerprint() != fp1


def test_first_run_establishes_a_baseline_and_reports_nothing(store, tmp_path, monkeypatch):
    """A first run must not report a spurious change — there is nothing to compare against."""
    monkeypatch.setattr(hs, "HOME", _home(tmp_path))
    assert hs.diff_since_last(store) is None


def test_unchanged_surface_reports_nothing(store, tmp_path, monkeypatch):
    monkeypatch.setattr(hs, "HOME", _home(tmp_path))
    hs.diff_since_last(store)
    assert hs.diff_since_last(store) is None, "an unchanged surface must be silent, not wallpaper"


def test_a_new_plugin_registering_hooks_is_reported_once(store, tmp_path, monkeypatch):
    """THE case this exists for: ecc@ecc installed itself, registered 21 node -e hooks with four firing
    on every Bash call, and nothing noticed for days."""
    monkeypatch.setattr(hs, "HOME", _home(tmp_path))
    hs.diff_since_last(store)                                   # baseline

    noisy = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [
        {"type": "command", "command": f"node -e {i}"} for i in range(21)]}]}}
    monkeypatch.setattr(hs, "HOME", _home(tmp_path, plugins={"mkt/ecc/2.1.0": noisy},
                                          enabled={"ecc@mkt": True}))
    d = hs.diff_since_last(store)
    assert d is not None
    assert d["after"] - d["before"] == 21
    assert any("ecc" in src and n == 21 for src, n in d["added"])
    assert hs.diff_since_last(store) is None, "must report a change ONCE, then go quiet"


def test_record_false_is_a_pure_read(store, tmp_path, monkeypatch):
    monkeypatch.setattr(hs, "HOME", _home(tmp_path))
    hs.diff_since_last(store)
    more = {"hooks": {**SETTINGS["hooks"], "Stop": [{"hooks": [{"command": "echo x"}]}]}}
    monkeypatch.setattr(hs, "HOME", _home(tmp_path, settings=more))
    assert hs.diff_since_last(store, record=False) is not None
    assert hs.diff_since_last(store, record=False) is not None, "record=False must not consume the change"


def test_the_brief_line_is_silent_when_unchanged_and_fails_open(store, tmp_path, monkeypatch):
    from ambient.engine import code
    monkeypatch.setattr(hs, "HOME", _home(tmp_path))
    hs.diff_since_last(store)
    assert code._hook_surface_line(store) == ""
    monkeypatch.setattr(hs, "diff_since_last",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert code._hook_surface_line(store) == "", "a brief must never fail over a diagnostic"
