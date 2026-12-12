"""The user's project nouns, mined from his repos — and the two guards that keep it from misfiring.

This exists because the router stalled at 79% with the residue being `heavy` asks landing in `plain`,
every one naming a domain noun (`C3`, `dwell`, `the config drift watch`) no regex could contain.

It bought ZERO points as a classifier feature — the binding constraint turned out to be the verb, not
the noun. It is kept as an input to the scout. These tests exist because it shipped two real bugs.
"""

import importlib.util
import pathlib

import pytest

from ambient.engine import project_vocab as pv

HOOK = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "route-hook.py"


def _repo(tmp_path, files: dict[str, str]):
    for rel, body in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    return tmp_path


# --------------------------------------------------------------- the two tiers

def test_distinctive_terms_are_strong():
    eng = {"budget", "cascade", "learn"}
    for t in ("action_autonomy", "drive-like-me", "voice-source backfill", "db.py", "STARK", "sqlcipher"):
        assert pv.classify_term(t, eng) == "strong", t


def test_ordinary_english_identifiers_are_weak_not_strong():
    """The whole safety story. `budget` and `learn` are real module names AND ordinary words; admitting
    them as strong would fire `heavy` on any sentence containing them."""
    eng = {"budget", "cascade", "learn", "code"}
    for t in ("budget", "cascade", "learn", "code"):
        assert pv.classify_term(t, eng) == "weak", t


def test_a_one_tier_filter_would_have_dropped_the_terms_this_exists_for():
    """The plan called for a single filter — reject every dictionary word. Measured, that rejects
    `dwell`, `backfill`, `autopilot`, `cascade`: exactly the nouns motivating the feature. This test
    pins WHY there are two tiers, so nobody simplifies it back."""
    eng = {"dwell", "backfill", "autopilot", "cascade"}
    for t in eng:
        assert pv.classify_term(t, eng) == "weak", f"{t} must survive as weak, not be dropped"


def test_structural_names_are_never_admitted():
    for t in ("main", "test", "utils", "config", "index", "server"):
        assert pv.classify_term(t, set()) is None, t


def test_destinations_are_never_admitted():
    """`github` got mined from repo names and READMEs, and re-created a bug fixed hours earlier: "ship
    and push everything to github" routed `heavy` again. Pushing TO somewhere produces nothing a
    reviewer can judge."""
    for t in ("github", "monorepo", "repo", "vercel", "railway", "desktop"):
        assert pv.classify_term(t, set()) is None, t


def test_verbs_are_never_admitted():
    """THE circular bug. `def ship()`, `def push()`, `def save()` land as weak terms — and weak terms are
    licensed by "a build verb is present", where the term IS the build verb. The gate goes vacuous."""
    for t in ("ship", "push", "save", "build", "deploy", "commit"):
        assert pv.classify_term(t, set()) is None, t


def test_vocab_verbs_match_the_router():
    """Two lists that must agree will not stay agreeing. This codebase already had `_BUILD_VERB` and
    `_VERBAL` diverge, which silently made a whole route unreachable — so pin it."""
    spec = importlib.util.spec_from_file_location("route_hook", HOOK)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    router_verbs = set(hook._BUILD_VERBS.split("|"))
    missing = router_verbs - pv._VERBS
    assert not missing, (
        f"the router knows build verbs the vocabulary does not exclude: {sorted(missing)}. "
        f"Each is a verb that could be mined as an identifier and then license itself.")


# --------------------------------------------------------------- it reads the local machine

def test_build_reads_the_given_repos_not_a_snapshot(tmp_path):
    a = _repo(tmp_path / "a", {"proj/alpha_engine.py": "def alpha_thing():\n    pass\n"})
    b = _repo(tmp_path / "b", {"proj/beta_engine.py": "def beta_thing():\n    pass\n"})
    va = pv.build(home=a, repos=["proj"])
    vb = pv.build(home=b, repos=["proj"])
    assert "alpha_engine" in va["strong"] and "alpha_engine" not in vb["strong"]
    assert pv.fingerprint(va) != pv.fingerprint(vb)


def test_an_empty_machine_yields_an_empty_vocabulary(tmp_path):
    v = pv.build(home=tmp_path, repos=["nope"])
    assert v == {"strong": [], "weak": []}


def test_load_degrades_to_empty_rather_than_raising(tmp_path):
    bad = tmp_path / "PROJECT-VOCAB.json"
    bad.write_text("{ not json")
    assert pv.load(bad) == {"strong": [], "weak": []}
    assert pv.load(tmp_path / "missing.json") == {"strong": [], "weak": []}


def test_a_strong_term_is_never_also_weak(tmp_path):
    v = pv.build(home=_repo(tmp_path, {"proj/cascade.py": "def cascade_run():\n    pass\n"}),
                 repos=["proj"])
    assert not (set(v["strong"]) & set(v["weak"]))


def test_patterns_match_on_word_boundaries(tmp_path):
    strong, weak = pv.as_patterns({"strong": ["dwell_tracker"], "weak": ["cascade"]})
    assert strong.search("fix the dwell_tracker please")
    assert not strong.search("predwell_trackerish")
    assert weak.search("the cascade broke")


def test_empty_vocabulary_yields_no_patterns():
    strong, weak = pv.as_patterns({"strong": [], "weak": []})
    assert strong is None and weak is None
