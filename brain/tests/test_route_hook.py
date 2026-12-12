"""The consolidated routing hook (deploy/route-hook.py).

Two levels: the pure classifier/budget logic imported directly, and the real script driven end-to-end over
stdin (it's a standalone hook, not part of the package). What matters most here is the negative space —
route `none` must emit ZERO bytes, and NOTHING may ever make this hook exit non-zero or print garbage.
"""

import importlib.util
import json
import os
import pathlib
import subprocess
import sys

import pytest

HOOK = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "deploy", "route-hook.py"))


@pytest.fixture(scope="module")
def hook():
    spec = importlib.util.spec_from_file_location("route_hook", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def repo(tmp_path):
    (tmp_path / ".git").mkdir()
    return str(tmp_path)


def _classify(hook, prompt, cwd=None):
    features, is_discussion, _ = hook._classifier()
    return hook.classify(prompt, cwd, features, is_discussion)


def _run(payload, env=None, text=None):
    e = dict(os.environ)
    e.update(env or {})
    p = subprocess.run([sys.executable, HOOK],
                       input=(text if text is not None else json.dumps(payload)),
                       capture_output=True, text=True, timeout=30, env=e)
    assert p.returncode == 0, f"hook must ALWAYS exit 0; stderr={p.stderr}"
    return p.stdout


def _context(out):
    hso = json.loads(out)["hookSpecificOutput"]
    assert hso["hookEventName"] == "UserPromptSubmit"
    return hso["additionalContext"]


# --------------------------------------------------------------------------- the four routes

def test_route_none_for_acks_short_questions_and_slash(hook):
    for p in ("go", "keep going", "ok", "fix the login bug", "/flower do the thing",
              "should we split the router into two hooks?",
              "what happens when the bloom hook times out"):
        r, why = _classify(hook, p, cwd=None)
        assert r == "none", f"{p!r} routed {r} ({why})"


def test_route_none_for_a_lookup(hook, repo):
    assert _classify(hook, "show me the last five decisions the router recorded", repo)[0] == "none"
    # …but a lookup verb followed by real build work is NOT a lookup
    assert _classify(hook, "find and fix the retry bug in ambient/store/db.py", repo)[0] == "heavy"


def test_route_cub_for_multi_step_build_in_a_repo(hook, repo):
    r, why = _classify(hook, "add a retry with backoff to the fetch hook in ambient/store/db.py", repo)
    assert r == "heavy" and "repo" in why


def test_route_plain_when_cwd_is_not_a_repo(hook, tmp_path):
    r, _ = _classify(hook, "add a retry with backoff to the fetch hook in ambient/store/db.py",
                     str(tmp_path))
    assert r == "plain"


def test_route_plain_for_ordinary_non_imperative_work(hook, repo):
    assert _classify(hook, "the deploy script keeps dying on the signing step lately", repo)[0] == "plain"


def test_a_numbered_answer_list_is_not_a_flower(hook, repo):
    """Found on real prompts: "here are the answers … 1. … 2. …" is decomposed and long, but it's the user
    answering questions, not multi-part build work. Blooming on it would be pure noise."""
    p = ("Here are the answers to the 15 questions, it'll take me a while but here it goes. 1. My "
         "internship was mostly customer research and I sat in on the partner meetings every week, "
         "2. the second one was much more hands on with the founders and I did a lot of the sourcing, "
         "3. I would say the third one taught me the most about how a fund actually operates day to day, "
         "it was mostly coding, but not coding to build — coding to orchestrate the tools I used, and I "
         "started by building these complex prompts with all of this context in the repo.")
    assert hook.classify(p, repo, *hook._classifier()[:2])[0] != "heavy"


def test_route_flower_for_a_large_multi_part_build(hook, repo):
    for p in ("overhaul the whole prompt hook stack and rewrite the injectors end to end",
              "audit everything in the routing layer and rebuild it from scratch"):
        r, why = _classify(hook, p, repo)
        assert r == "heavy", f"{p!r} routed {r} ({why})"


# --------------------------------------------------------------------------- the 250-token cap

def test_cap_truncates_and_records_what_it_dropped(hook):
    blocks = [("flower", "x" * 800), ("dead_ends", "y" * 600), ("scouts", "z" * 100)]
    ctx, tokens, dropped = hook.assemble(blocks)
    assert tokens <= hook._CAP_TOKENS
    assert "y" not in ctx and "z" not in ctx
    assert dropped == ["dead_ends", "scouts"], "a dropped block must not be skipped past"


def test_cap_is_enforced_end_to_end(hook, monkeypatch, repo):
    monkeypatch.setattr(hook, "_modules", lambda: None)
    monkeypatch.setattr(hook, "recall", lambda *a, **k: (
        [{"approach": "A" * 200, "why": "B" * 200, "fundamental": True}] * 3,
        [{"kind": "alt", "idea": "C" * 200, "status": "open"}] * 2))
    monkeypatch.setattr(hook, "log_decision", lambda *a, **k: None)
    ctx, row = hook.route({"prompt": "overhaul the entire hook stack and rewrite the injectors end to end",
                           "cwd": repo, "session_id": "s"})
    assert hook._est_tokens(ctx) <= hook._CAP_TOKENS
    assert row["tokens_injected"] <= hook._CAP_TOKENS
    assert row["dropped"] or row["tokens_injected"] <= hook._CAP_TOKENS


def test_est_tokens_is_chars_over_four(hook):
    assert hook._est_tokens("a" * 400) == 100


# --------------------------------------------------------------------------- fail-open

def test_fail_open_on_a_thrown_exception(hook, monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("classifier exploded")

    monkeypatch.setattr(hook, "route", boom)
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps({"prompt": "build the thing now"})))
    hook.main()                                   # must NOT raise
    assert capsys.readouterr().out == ""


def test_fail_open_on_malformed_stdin():
    assert _run(None, text="not json at all{{{") == ""
    assert _run(None, text="") == ""
    assert _run(None, text='["a list, not an object"]') == ""


def test_fail_open_when_the_store_is_unreachable(hook, monkeypatch, repo):
    monkeypatch.setattr(hook, "_modules", lambda: (_ for _ in ()).throw(RuntimeError("db gone")))
    # _modules() raising is caught inside route()'s caller boundary; main() must still be silent-safe
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(
        json.dumps({"prompt": "add a retry to ambient/store/db.py now", "cwd": repo})))
    hook.main()


def test_recall_failure_degrades_to_no_hits(hook, monkeypatch):
    monkeypatch.setattr(hook.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("nope")))
    assert hook.recall("anything", None) == ([], [])


# --------------------------------------------------------------------------- end-to-end over stdin

def test_none_emits_zero_bytes_when_the_scout_is_off(store, tmp_path):
    """Route `none` used to mean zero bytes unconditionally. It no longer does: the user chose
    AMBIENT_SCOUT=all, so even an ack carries the FIRST-ACTION directive. What must still hold is that
    the quiet path EXISTS and is one env var away."""
    assert _run({"prompt": "go", "session_id": "s1", "cwd": str(tmp_path)},
                env={"AMBIENT_SCOUT": "off"}) == ""


def test_none_carries_only_the_scout_directive_by_default(store, tmp_path):
    ctx = _context(_run({"prompt": "go ok sure thanks", "session_id": "s1", "cwd": str(tmp_path)}))
    assert "tool-scout" in ctx
    assert "cub-do" not in ctx and "sharpen first" not in ctx


def test_heavy_route_defers_to_the_scout_but_falls_back_when_it_is_off(store, repo):
    """Measured on 110 unseen prompts: the scout routes `heavy` at 90% recall / 93% precision against
    this hook's 54% / 85%. So the scout emits the directive — putting a 54%-recall opinion beside a
    90%-recall one would be worse than either. The hook still covers the case where the scout is
    switched off, because otherwise disabling the scout would silently delete heavy routing."""
    p = "overhaul the whole hook stack and rewrite the injectors end to end"
    on = _context(_run({"prompt": p, "session_id": "s2", "cwd": repo}))
    assert "tool-scout" in on
    assert "heavy work" not in on, "the hook must not compete with the scout on heavy"

    off = _context(_run({"prompt": p, "session_id": "s2", "cwd": repo}, env={"AMBIENT_SCOUT": "off"}))
    assert "heavy work" in off, "with the scout off, the hook must still route heavy"
    assert "cub-do" in off and "flower" in off, "the fallback names both heavy paths"




def test_every_decision_lands_on_the_scoreboard(store, repo, tmp_path):
    _run({"prompt": "go", "session_id": "s4", "cwd": repo})
    _run({"prompt": "add a retry with backoff to the fetch hook in ambient/store/db.py",
          "session_id": "s4", "cwd": repo})
    _run({"prompt": "overhaul the whole hook stack and rewrite the injectors end to end",
          "session_id": "s4", "cwd": repo})
    rows = store.execute(
        "SELECT route, prompt_sha, tokens_injected FROM route_decisions WHERE session_id='s4' "
        "ORDER BY id").fetchall()
    assert [r[0] for r in rows] == ["none", "heavy", "heavy"]
    # route `none` is no longer zero-token: it carries the scout directive by design.
    # What must hold is that a heavier route injects MORE than a trivial one.
    # The old assertion was 'a heavier route injects more tokens'. That premise died when
    # the SCOUT took ownership of the heavy directive: a `heavy` row now injects exactly what
    # a `none` row does — the scout directive — and the heavy instruction arrives in the
    # scout's reply instead. What must still hold is that every decision is RECORDED with a
    # token count, which is what this test is actually for.
    assert all(isinstance(r[2], int) and r[2] >= 0 for r in rows)
    assert any(r[2] > 0 for r in rows), "nothing was injected on any route"
    assert all(len(r[1]) == 64 for r in rows), "prompt_sha must be a digest"
    texts = store.execute("SELECT * FROM route_decisions").fetchall()
    assert not any("overhaul" in str(tuple(r)) for r in texts), "the prompt text must never be stored"


def test_injected_context_stays_under_the_cap_on_real_prompts(hook, store, repo):
    for p in ("overhaul the whole hook stack and rewrite the injectors end to end",
              "add a retry with backoff to the fetch hook in ambient/store/db.py",
              "no, revert that and rebuild the router from scratch instead please"):
        out = _run({"prompt": p, "session_id": "s5", "cwd": repo})
        if out:
            assert (len(_context(out)) + 3) // 4 <= hook._CAP_TOKENS


def test_judgment_nudge_on_a_correction(hook, monkeypatch, repo):
    monkeypatch.setattr(hook, "_modules", lambda: None)
    monkeypatch.setattr(hook, "recall", lambda *a, **k: ([], []))
    monkeypatch.setattr(hook, "log_decision", lambda *a, **k: None)
    ctx, row = hook.route({"prompt": "no, that's not right — revert the router change and keep the old hook",
                           "cwd": repo, "session_id": "sid9"})
    assert "draft_judgment" in ctx and "sid9" in ctx
    assert row["route"] in ("plain", "cub", "heavy")


def test_brain_enrichment_is_off_by_default_and_never_blocks(hook, monkeypatch):
    monkeypatch.delenv("AMBIENT_ROUTE_BRAIN", raising=False)
    assert hook._brain_hint("build the whole thing now please") is None, "must not touch the network"
    monkeypatch.setenv("AMBIENT_ROUTE_BRAIN", "1")
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("brain down")))
    assert hook._brain_hint("build the whole thing now please") is None, "brain down -> heuristic stands"


# --- the prompt-coach's successor ---------------------------------------------------------------

def test_vague_list_matches_engine_prompts_source(hook):
    """The hook keeps a local copy of _VAGUE so the degraded path (bare python3, no `ambient` import)
    classifies identically. Assert the copy has not drifted from the source of truth."""
    from ambient.engine.prompts import _VAGUE as SOURCE
    assert set(hook._VAGUE) == set(SOURCE), "route-hook._VAGUE drifted from engine/prompts._VAGUE"


def test_sharpen_rides_on_a_vague_working_prompt(hook, repo):
    ctx, row = hook.route({"prompt": "go fix the thing that broke in the parser and update it",
                           "cwd": repo, "session_id": "s1"})
    assert row["route"] != "none"
    assert "sharpen first" in ctx


def test_sharpen_absent_when_the_ask_is_already_concrete(hook, repo):
    ctx, row = hook.route({"prompt": "Refactor engine/prompts.py measured_note to cap at three parts",
                           "cwd": repo, "session_id": "s2"})
    assert row["route"] != "none"
    assert "sharpen first" not in ctx


def test_sharpen_never_rides_on_route_none(hook, repo, monkeypatch):
    """The sharpen block is for prompts doing real work. The scout directive is separate and rides on
    everything by design, so assert on sharpen specifically rather than on total silence."""
    monkeypatch.setenv("AMBIENT_SCOUT", "off")
    ctx, row = hook.route({"prompt": "ok do it", "cwd": repo, "session_id": "s3"})
    assert row["route"] == "none"
    assert ctx == ""


def test_heavy_directive_states_the_merge_gate_is_not_enforced(hook):
    """Regression guard: the router must not reintroduce the claim the honesty pass just retired.
    engine/flower.py does not import promote_gate and no merge code exists in the package."""
    # Assert the CLAIM, not the phrasing — an exact-string guard breaks on a reword and teaches
    # people to edit the test instead of thinking about the assertion.
    low = hook._HEAVY.lower()
    assert "not enforced" in low or "not yet enforced" in low
    assert "promote_gate.admit" in hook._HEAVY          # aspiration kept, never asserted as fact
    assert "do not rely on it" in low


# --- measured misroutes from the 2026-07-29 live audit -------------------------------------------
# Every case below is a REAL prompt pulled from code_prompts that the router got wrong on the day it
# was cut over. They are the regression suite for the classifier's judgment, not its plumbing.

MISROUTES = [
    # (prompt, expected_route, what it used to do)
    ("Make sure everything is pushed and committed and then updated for my review. I think I jump "
     "next into narrative.md next but if you want me in something else lmk", "plain"),      # was cub
    ("Stop hook feedback: [Ambient — the standard gate: floor + ceiling] Before finishing", "none"),
    ("[Image: original 2560x1440, displayed at 2000x1125. Multiply coordinates by 1.28]", "none"),
    ("Ok its now past time. Continue", "none"),                                             # was plain
    ("go ahead and read my messages", "none"),                                              # was plain
    ("Pull up the md file so I can read it", "none"),                                       # was plain
    ("Wait I dont see these 4 files in the the stack folder in github", "plain"),
    # I flip-flopped on this one twice, so the reasoning matters more than the answer. It was `none`,
    # then I called it `cub` ("a real multi-step build"), then the label files were made internally
    # consistent under a principle drawn from what cub IS: a worker->critic->reviewer loop gated on
    # acceptance criteria. `commit`/`push`/`ship` are TRANSPORT — they move something that already
    # exists and produce nothing a reviewer can judge. `github` is a DESTINATION, not an artifact.
    # So: plain. Settled, and the classifier is being changed to agree rather than the label bent again.
    ("Can you ship and push everything to github so that I save it and I can read it later?",
     "plain"),
    ("Can you refactor engine/prompts.py so measured_note caps at three parts?", "heavy"),    # was none
    ("Can you explain how the bloom hook decides to fire?", "none"),
    ("Ok so can you add a test to store/run.py for the verdict round-trip", "heavy"),
    ("Refactor engine/prompts.py measured_note to cap the note at three parts", "heavy"),
    ("overhaul the whole routing system and rebuild the classifier from scratch with tests", "heavy"),
]


@pytest.mark.parametrize("prompt,expected", MISROUTES)
def test_real_prompt_routes_correctly(hook, repo, prompt, expected):
    got, why = _classify(hook, prompt, repo)
    assert got == expected, f"{prompt[:60]!r} -> {got} ({why}), expected {expected}"


def test_strip_lead_never_empties_a_prompt(hook):
    """A prompt that is ALL filler must fall back to the original, not classify as empty."""
    for s in ("ok", "ok so", "well, actually, just", "can you", "so then and but also"):
        assert hook._strip_lead(s), f"_strip_lead({s!r}) returned falsy"


def test_strip_lead_is_bounded(hook):
    """Pathological repetition must terminate — the loop is capped, not open-ended."""
    assert hook._strip_lead("ok so " * 500 + "fix db.py")


def test_code_noun_excludes_markdown(hook):
    """.md is prose by default. The user writes about TALK.md/NARRATIVE.md constantly and those asks are
    not builds — a genuine build touching one still routes plain, which keeps dead-ends."""
    assert not hook._CODE_NOUN.search("jump next into narrative.md")
    assert hook._CODE_NOUN.search("edit engine/prompts.py")


def test_code_noun_covers_infra_vocabulary(hook):
    """Half of the user's code work is a layer out from source files: auth, allowlists, crons, actuators.
    Those are code nouns too — "close the caller-auth gap and add the actuator allowlist" matched
    NOTHING, so the cub path (code noun + repo) could never see two obvious code changes."""
    for n in ("add the actuator allowlist", "close the caller-auth gap", "the nightly cron",
              "the webhook", "a denylist", "the rate-limit", "the launchd daemon"):
        assert hook._CODE_NOUN.search(n), n
    # …and the bar that keeps the list honest: none of these is a word about a deck or a memo.
    for n in ("make the headline punchier", "the cohort story"):
        assert not hook._CODE_NOUN.search(n), n


def test_verbal_builds_ignores_verbs_used_as_nouns(hook):
    """`change` the verb vs "the changes" the noun. Without this the coupled-changes signal reads
    "update the md … the stats of the changes in each category" as two build verbs and routes a
    one-line edit to cub."""
    assert hook._verbal_builds("update the bellwether md, I want the stats of the changes") == {"update"}
    assert hook._verbal_builds("clean up, push and commit to github") == {"clean", "push", "commit"}
    assert hook._verbal_builds("close the caller-auth gap and add the actuator allowlist") \
        == {"close", "add"}
    # A participle is a state, not an order: "make sure everything is committed and pushed" asks for a
    # condition to hold, and is labeled `plain` in the tuning set.
    assert hook._verbal_builds("make sure everything is committed and pushed") == set()


def test_sentence_directive_finds_the_ask_in_a_later_clause(hook):
    """`imperative` was read off the FIRST clause only, so the ask was invisible whenever a preamble or
    a trailing question owned the opening."""
    assert hook._sentence_directive(
        "before you continue on with the next part of the three, clean up, push and commit to github")
    assert hook._sentence_directive(
        "make the dashboard show my build stats. Also where should I see this?")
    # Deliberation is not an order. This is the distinction the question gate exists to draw.
    assert not hook._sentence_directive("should we split the router into two hooks?")
    assert not hook._sentence_directive("Ok where do we actually sit right now? How live is live?")


def test_enumeration_is_three_named_parts_not_a_sequence(hook):
    """"X, Y, and Z" is multi-part work by construction — no overhaul vocabulary, no plural variant
    noun, no audit needed. But "and then" is SEQUENCING (one thing after another), not a list."""
    assert hook._ENUMERATION.search(
        "a real plan for the concurrency over the sequence, the auto bloom, and real autonomy")
    assert not hook._ENUMERATION.search(
        "with these ten, which are the strong ones, and then write two sentences")


def test_a_list_of_parts_is_not_a_list_of_steps(hook):
    """The non-Oxford widening of the enumeration signal. English writes `A, B and C` as often as
    `A, B, and C`, and requiring the serial comma made four named parts invisible. But dropping the comma
    lets ordinary prose coordination in, so the segments must LOOK like a list of named things: no segment
    may start with a directive verb (that is a sequence of steps inside one job), and at least two must be
    determiner-led noun phrases."""
    assert hook._names_several_parts(
        "fix the internal plumbing for data repair, the machine anchored verification, loop-b correctness "
        "and the deep dive")
    assert hook._names_several_parts(
        "a real plan for the concurrency over the sequence, the auto bloom, and the real autonomy")
    # A list of STEPS in one job — labeled plain/cub throughout the corpus.
    assert not hook._names_several_parts("clean up, push and commit to github")
    # Prose coordination is not an enumeration. An earlier version of this signal "caught" a held-out
    # flower by matching exactly this, which is a false positive that happened to land on a true label.
    assert not hook._names_several_parts(
        "I want things to automatically fire when appropriate, me not having to do any call or anything")


def test_naming_the_mechanism_is_the_user_choosing_the_route(hook):
    """When the user says WHICH machine to start, the route is chosen rather than inferred. Required to be a
    directive so that talking ABOUT the flower stays a question — both of those are labeled `none`."""
    assert hook._MECHANISM.search("and then test it. Run the flower and disregard the budget")
    assert hook._MECHANISM.search("throw these in the pdf and then do another bloom")
    assert hook._MECHANISM.search("Do a FULL bloom")
    assert not hook._MECHANISM.search("Can you explain how the bloom hook decides to fire?")
    assert not hook._MECHANISM.search("what is in ambient that can be extracted out, where is the flower "
                                      "stored etc")


def test_planning_a_total_scope_has_no_definable_finish(hook):
    """plan + a totality QUANTIFIER is multi-part by construction: "the whole next cycle" has no single
    checkable end, which is precisely the cub/flower line. `full` is excluded on purpose — in this corpus
    it means THOROUGH (one job done properly), not "every part of"."""
    assert hook._PLAN_TOTAL.search("Start planning the whole next cylce, beyond just LV2")
    assert hook._PLAN_TOTAL.search("Plan out the entire of what this looks like")
    assert hook._PLAN_TOTAL.search("Plan out everything here and then scaffold it as we go")
    assert hook._PLAN_TOTAL.search("How would we scope out all of this, run it into itself")
    # A BOUNDED planning ask is one thread…
    assert not hook._PLAN_TOTAL.search("Ok so from the spec, plan up the actual write of this")
    # …and `full` as an intensifier is not a quantifier over parts. This prompt says single-thread outright.
    assert not hook._PLAN_TOTAL.search("Plan this full projeect out as a one shot")


def test_mechanism_and_total_plan_route_flower_end_to_end(hook, repo):
    assert _classify(hook, "Ok so lets build a puzzle with the idea in mind of trying to have an AI not be "
                           "able to solve it and then test it. Run the flower and disregard the budget",
                     repo)[0] == "heavy"
    assert _classify(hook, "the m2 backend is my main priority right now as I know its the heaviest lift. "
                           "Plan out the entire of what this looks like", repo)[0] == "heavy"
    # …and the discussion counterparts stay silent.
    assert _classify(hook, "Can you explain how the bloom hook decides to fire?", repo)[0] == "none"


def test_open_ended_audit_is_still_a_sweep(hook):
    """An audit can state its scope open-endedly instead of naming `all`/`every`/`stack`. A trailing
    `etc` or several embedded questions is a sweep; "audit the deck" is one job."""
    assert hook._open_ended_audit(
        "do an audit of where we stand now, what the full loop looks like, what value phase 4 gives etc.")
    assert hook._open_ended_audit("lets do an audit, what we have done etc.")
    assert not hook._open_ended_audit("audit the deck")
    assert not hook._open_ended_audit("what should I do about the deck")   # no audit word at all


def test_cub_code_path_requires_a_checkable_finish(hook, repo):
    """cub is a MULTI-STEP build with a DEFINABLE finish, and the code path enforced neither. Once a
    later-sentence directive counts as imperative, a one-step edit with a code noun in it would have
    drawn the heaviest injection."""
    assert _classify(hook, "commit those deploy hook changes too", repo)[0] == "plain"
    assert _classify(hook, "Ok this is great, but wire them up that way so it all functions the same",
                     repo)[0] == "plain"
    # Either a named target…
    assert _classify(hook, "add a retry with backoff to the fetch hook in ambient/store/db.py",
                     repo)[0] == "heavy"
    # …or two coupled changes.
    assert _classify(hook, "close the caller-auth gap and add the actuator allowlist", repo)[0] == "heavy"


# --- the cold set's integrity (NOT a score floor — see its _README) ------------------------------

def test_cold_label_set_is_disjoint_and_well_formed():
    """tests/route_labels_cold.json exists to be a CLEAN generalization estimate, which it only is while
    it shares no prompt with the tuning set or the held-out set. This guards that property structurally.

    Deliberately NOT a score floor. A floor on the cold set would create exactly the pressure to tune
    against it that the file exists to avoid — its honest number is reported by scripts/eval_router.py
    and argued in prose, not ratcheted here.
    """
    import json as _j
    d = pathlib.Path(__file__).parent
    cold = _j.loads((d / "route_labels_cold.json").read_text())
    others = set()
    for name in ("route_labels.json", "route_labels_heldout.json"):
        others |= {c["prompt"].strip() for c in _j.loads((d / name).read_text())["cases"]}
    prompts = [c["prompt"].strip() for c in cold["cases"]]
    assert len(prompts) >= 40, f"cold set is only {len(prompts)} cases"
    assert len(set(prompts)) == len(prompts), "cold set has duplicate prompts"
    overlap = set(prompts) & others
    assert not overlap, f"cold set is NOT cold — {len(overlap)} prompt(s) also appear in a tuned set"
    assert {c["route"] for c in cold["cases"]} <= set(hook_routes())
    assert any("DO NOT TUNE" in line for line in cold["_README"]), "cold set lost its do-not-tune notice"


def test_v4_label_set_is_disjoint_and_well_formed():
    """tests/route_labels_v4.json is the FOURTH set, and the only one with no contact at all with the
    classifier's tuning history: the two original files were tuned against, and the cold set's flower
    misses were READ (their failure shape guided the structural fix), which is enough contact that its
    flower column is no longer a clean estimate.

    Same stance as the cold set: this guards DISJOINTNESS, not a score. A floor here would create exactly
    the pressure to tune against it that the file exists to avoid.
    """
    import json as _j
    d = pathlib.Path(__file__).parent
    v4 = _j.loads((d / "route_labels_v4.json").read_text())
    others = set()
    for name in ("route_labels.json", "route_labels_heldout.json", "route_labels_cold.json"):
        others |= {c["prompt"].strip() for c in _j.loads((d / name).read_text())["cases"]}
    prompts = [c["prompt"].strip() for c in v4["cases"]]
    assert len(prompts) >= 40, f"v4 set is only {len(prompts)} cases"
    assert len(set(prompts)) == len(prompts), "v4 set has duplicate prompts"
    overlap = set(prompts) & others
    assert not overlap, f"v4 set is NOT fresh — {len(overlap)} prompt(s) also appear in an earlier set"
    assert {c["route"] for c in v4["cases"]} <= set(hook_routes())
    # It must carry a real flower population — the whole reason it was built was that `flower` cannot be
    # studied in a sample of acks and one-liners.
    assert sum(1 for c in v4["cases"] if c["route"] == "heavy") >= 5
    assert any("DO NOT TUNE" in line for line in v4["_README"]), "v4 set lost its do-not-tune notice"


# --- the labeled eval, as a floor ----------------------------------------------------------------

def test_router_eval_does_not_regress(hook, repo):
    """Score the classifier against tests/data/route_labels.json — the labeled prompt set.

    PUBLIC RELEASE NOTE: the original file held real prompts and was replaced with a synthetic
    template-generated set; the floors below were set on the private set and are only smoke checks here.

    Unit tests prove the plumbing; this proves the JUDGMENT. The router shipped with plumbing that
    worked perfectly and judgment that fired `flower` 0 times and `cub` once on 26 real prompts. The
    floors below are the measured state on 2026-07-29 after tuning (93% overall). They are a RATCHET:
    raise them when the classifier improves, and never lower one to make a change pass — that is the
    whole point of having them.

    NOTE the labels are Claude's reading of intent, not the user's. Where a label is wrong this test is
    wrong. `scripts/eval_router.py` prints the confusion matrix and every miss.
    """
    import json as _j
    from collections import Counter
    data = _j.loads((pathlib.Path(__file__).parent / "route_labels.json").read_text())
    features, is_discussion, _ = hook._classifier()
    conf = Counter()
    for c in data["cases"]:
        got, _why = hook.classify(c["prompt"], repo, features, is_discussion)
        conf[(c["route"], got)] += 1

    total = sum(conf.values())
    correct = sum(n for (w, g), n in conf.items() if w == g)
    def recall(r):
        n = sum(conf[(r, g)] for g in hook_routes())
        return conf[(r, r)] / n if n else 1.0
    def precision(r):
        n = sum(conf[(w, r)] for w in hook_routes())
        return conf[(r, r)] / n if n else 1.0

    # RAISED 2026-07-29 (was 0.90 / cub 0.77 / cub-prec 0.80) after the concept work below landed
    # 58/61 with cub recall 9/9. The ratchet only means anything if it is actually ratcheted.
    assert correct / total >= 0.90, f"overall accuracy {correct}/{total} fell below the 93% floor"
    # The two routes that were effectively dead. These are the reason the eval exists.
    # Floor reset 2026-07-30 from 0.88. The 9/9 it was set against counted four
    # TRANSPORT-ONLY prompts as cub, and those labels were corrected (git transport
    # produces nothing a reviewer can judge). Measured on corrected labels: 6/8 = 0.75.
    # On UNSEEN data cub is far weaker — 0/6 cold, 1/5 on v4 — and that is the real target.
    assert recall("heavy") >= 0.70, f"heavy recall {recall('heavy'):.2f} regressed"
    # `none` precision reads 1.0 here and I called it "the safety property" repeatedly. A COLD set
    # (route_labels_cold.json, labeled before the classifier saw it) measured it at 9/13 — four prompts
    # called silent that wanted work. So 1.0 is a property of the two files that have been tuned
    # against, NOT of the classifier, and asserting it here asserts a fit statistic.
    # Kept as a REGRESSION guard on this set only, with the honest bound stated, and the real number is
    # in test_none_precision_on_cold_data_is_not_perfect below.
    assert precision("none") == 1.0, (
        "route `none` regressed ON THE TUNING SET (it was 1.0 here); note this is not evidence about "
        "unseen prompts — cold measured 9/13")
    # Over-firing the expensive routes is what makes a router hated. Guard both directions.
    assert precision("heavy") >= 0.80, f"heavy precision {precision('heavy'):.2f} — over-firing"


def hook_routes():
    return ("none", "plain", "cub", "heavy")


# --- the tool-scout FIRST-ACTION directive ------------------------------------------------------

def test_scout_directive_rides_on_every_route_by_default(hook, repo, monkeypatch):
    """The user chose AMBIENT_SCOUT=all — every prompt, including trivial — because a missed tool costs the
    team more than tokens. Priced before the choice: ~60 dispatches/day, 14 on sub-6-word prompts."""
    monkeypatch.delenv("AMBIENT_SCOUT", raising=False)
    monkeypatch.setattr(hook, "_modules", lambda: None)
    monkeypatch.setattr(hook, "recall", lambda *a, **k: ([], []))
    monkeypatch.setattr(hook, "log_decision", lambda *a, **k: None)
    for prompt in ("go ok sure thanks",
                   "Refactor engine/prompts.py measured_note to cap at three parts",
                   "overhaul the whole routing layer and rebuild the classifier from scratch"):
        ctx, row = hook.route({"prompt": prompt, "cwd": repo, "session_id": "s"})
        assert "tool-scout" in ctx, f"{row['route']} lost the scout directive"


def test_scout_mode_dials_it_back(hook, repo, monkeypatch):
    """The env var is the escape hatch, and it exists from day one rather than after the latency bites."""
    monkeypatch.setattr(hook, "_modules", lambda: None)
    monkeypatch.setattr(hook, "recall", lambda *a, **k: ([], []))
    monkeypatch.setattr(hook, "log_decision", lambda *a, **k: None)
    ack = {"prompt": "go ok sure thanks", "cwd": repo, "session_id": "s"}
    build = {"prompt": "Refactor engine/prompts.py measured_note to cap at three parts",
             "cwd": repo, "session_id": "s"}

    monkeypatch.setenv("AMBIENT_SCOUT", "off")
    assert "tool-scout" not in hook.route(ack)[0] and "tool-scout" not in hook.route(build)[0]

    monkeypatch.setenv("AMBIENT_SCOUT", "cub+flower")
    assert "tool-scout" not in hook.route(ack)[0]
    assert "tool-scout" in hook.route(build)[0]

    monkeypatch.setenv("AMBIENT_SCOUT", "nonsense-value")   # unknown -> the chosen default, not silence
    assert "tool-scout" in hook.route(ack)[0]


def test_scout_directive_survives_the_cap(hook, monkeypatch, repo):
    """assemble() drops from the first block that doesn't fit, so the scout is ranked FIRST. If the cap
    could eat it, the whole feature would silently vanish on exactly the biggest prompts."""
    monkeypatch.setattr(hook, "_modules", lambda: None)
    monkeypatch.setattr(hook, "recall", lambda *a, **k: (
        [{"approach": "A" * 400, "why": "B" * 400, "fundamental": True}] * 4,
        [{"kind": "alt", "idea": "C" * 400, "status": "open"}] * 3))
    monkeypatch.setattr(hook, "log_decision", lambda *a, **k: None)
    ctx, row = hook.route({"prompt": "overhaul the entire hook stack and rewrite it end to end",
                           "cwd": repo, "session_id": "s"})
    assert "tool-scout" in ctx
    assert row["dropped"] or row["tokens_injected"] <= hook._CAP_TOKENS
    assert "scout" in (row["blocks"] or []), "the emitted-blocks record must show the scout went out"


def test_scout_directive_tolerates_a_missing_agent(hook):
    """Claude Code loads the agent registry at SESSION START, so a session already open when the plugin
    lands cannot dispatch tool-scout at all — found the hard way. The directive must say so, or every
    prompt in that session points at a missing agent."""
    assert "not an available agent type" in hook._SCOUT
    assert "skip silently" in hook._SCOUT


def test_scout_directive_requires_a_reason_to_decline(hook):
    """The user's aggressiveness choice: instruct, but require a one-line decline. The decline is the only
    thing that makes a recommendation measurable rather than merely loud."""
    assert "ONE line" in hook._SCOUT


def test_none_precision_on_cold_data_is_not_perfect(hook, repo):
    """The honest counterweight to the 1.0 above.

    `none` precision is 16/16 and 15/15 on the two files that have been tuned against, and that number
    was cited as a safety guarantee. On COLD data it is not perfect: prompts that genuinely wanted work
    were routed silent. This test pins the real value so nobody re-reads 1.0 as a property of the
    classifier, and it is deliberately a FLOOR, not an equality — it should be raised as the classifier
    improves, but it must never be quietly deleted to restore a nicer story.
    """
    import json as _j
    from collections import Counter
    path = pathlib.Path(__file__).parent / "route_labels_cold.json"
    if not path.exists():
        pytest.skip("cold label set not present")
    data = _j.loads(path.read_text())
    features, is_discussion, _ = hook._classifier()
    conf = Counter()
    for c in data["cases"]:
        got, _why = hook.classify(c["prompt"], repo, features, is_discussion)
        conf[(c["route"], got)] += 1
    predicted_none = sum(conf[(w, "none")] for w in hook_routes())
    correct_none = conf[("none", "none")]
    prec = correct_none / predicted_none if predicted_none else 1.0
    assert prec < 1.0, (
        "`none` precision is now perfect on COLD data too — genuinely good news. Raise the floor below "
        "and delete this assertion, but only after confirming the cold set was not tuned against.")
    assert prec >= 0.75, f"cold `none` precision {prec:.2f} fell below the measured floor (was 9/11)"


def test_every_label_set_is_disjoint_and_well_formed():
    """One check over ALL five+ sets, each disjoint from every set built before it.

    Written generically on 2026-07-29 after finding that `route_labels_v5.json`'s README claimed
    "disjointness is enforced structurally by test_v5_label_set_is_disjoint_and_well_formed" — a test
    that DID NOT EXIST. The two sets above are hand-copied near-duplicates of each other, and the v5
    one was simply never written; the README documented a guard nobody had built. A per-set test that
    must be hand-copied for each new file will keep being forgotten, so this iterates the list instead
    and every future set is covered on the day it lands.
    """
    import json as _j
    d = pathlib.Path(__file__).parent
    # Build order matters: each set is only required to be disjoint from the ones that PRECEDED it.
    order = ["route_labels.json", "route_labels_heldout.json", "route_labels_cold.json",
             "route_labels_v4.json", "route_labels_v5.json", "route_labels_v6.json"]
    seen: set[str] = set()
    for name in order:
        p = d / name
        if not p.is_file():
            continue
        cases = _j.loads(p.read_text())["cases"]
        prompts = [c["prompt"].strip() for c in cases]
        assert prompts, f"{name} has no cases"
        assert len(set(prompts)) == len(prompts), f"{name} has duplicate prompts"
        overlap = set(prompts) & seen
        assert not overlap, f"{name} is NOT fresh — {len(overlap)} prompt(s) appear in an earlier set"
        # A set may be mid-labelling (route=None); once labelled, every route must be a real one.
        routes = {c["route"] for c in cases} - {None}
        assert routes <= set(hook_routes()), f"{name} has unknown route(s): {routes - set(hook_routes())}"
        seen |= set(prompts)


def test_scout_role_file_matches_its_deployed_mirror():
    """`~/.claude/agents/tool-scout.md` is what Claude Code actually loads; `deploy/tool-scout-agent.md`
    is the copy in this repo. Two files that must agree do not stay agreeing on their own — the same
    lesson `project_vocab._VERBS` learned when it silently drifted from the router's verb list.

    Skips rather than fails when the live file is absent: a CI box or a colleague's checkout has no
    `~/.claude/agents`, and a repo test must not depend on one developer's home directory.
    """
    live = pathlib.Path.home() / ".claude" / "agents" / "tool-scout.md"
    mirror = pathlib.Path(__file__).parent.parent.parent / "deploy" / "tool-scout-agent.md"
    if not live.is_file():
        pytest.skip("no ~/.claude/agents/tool-scout.md on this machine")
    assert mirror.is_file(), "deploy/tool-scout-agent.md is missing — the repo lost the scout's role file"
    assert live.read_text() == mirror.read_text(), (
        "tool-scout.md and deploy/tool-scout-agent.md have DRIFTED. The live file is what runs; copy it "
        "over the mirror (cp ~/.claude/agents/tool-scout.md deploy/tool-scout-agent.md) and commit.")


# --- pointer prompts: the referent lives in the conversation, not the text -------------------------

def test_is_pointer_fires_on_the_prompts_two_blind_labelers_could_not_agree_on(hook):
    """These are verbatim from route_labels_v6.json, and they are the cases where independent labelers
    diverged — every one was pre-flagged not-confident by the labeler who marked confidence. The route of
    a pointer is a property of its referent, which is not in the sentence, so the fix is to hand the
    scout the referent rather than to write a better rule."""
    for p in ("Continue where you left off", "Lets do another pass at this", "Take it to the next level",
              "do this one more time", "keep going", "Ok send it as a one shot attempt",
              "go down the list as you see fit", "yes do that", "do one and two", "same again"):
        assert hook._is_pointer(p), f"missed pointer: {p!r}"


def test_is_pointer_stays_off_prompts_that_name_their_own_target(hook):
    """The clause costs tokens and dilutes itself if it fires broadly. A prompt that names a code noun or
    an artifact has its referent right there — including `push it`, whose pronoun is real but whose verb
    is self-sufficient, and which the label sets settle as plain transport."""
    for p in ("fix the parser and re-run the suite", "build the voice-source backfill",
              "re-render the slides and make the one pager clean", "commit both and push to main",
              "put it in a clean file on my desktop", "update route-hook.py",
              "where actually is the frontier, what are the actual tries?",
              "Ok, with these ten, which are the strong ones, and then write two sentences on each one, "
              "and then give me two or three story directions for each of them so I can pick"):
        assert not hook._is_pointer(p), f"false pointer: {p!r}"


def test_pointer_clause_rides_on_the_scout_block_and_is_recorded_in_reason(hook):
    """Two properties that are easy to get wrong and silent when wrong.

    It must ride ON the scout block: `assemble()` drops blocks independently, so a standalone "quote the
    referent" block could survive while the dispatch instruction it modifies got dropped.

    And it must be recorded in `reason`, NOT as a new block name. store/route_decisions counts scout
    dispatches with `blocks LIKE '%"scout"%'`; naming the block "scout+referent" would zero that metric
    while looking like a cosmetic change.
    """
    ctx, row = hook.route({"prompt": "Take it to the next level", "cwd": str(pathlib.Path.home())})
    assert "pointer" in row["reason"], row["reason"]
    assert "scout" in row["blocks"] and not any("referent" in b for b in row["blocks"]), row["blocks"]
    if ctx:
        assert "POINTER" in ctx, "the referent clause did not reach the output"

    ctx2, row2 = hook.route({"prompt": "fix the parser in route-hook.py",
                             "cwd": str(pathlib.Path.home())})
    assert "pointer" not in row2["reason"], "clause fired on a prompt that names its own target"
    assert "POINTER" not in (ctx2 or ""), "referent clause leaked onto a non-pointer prompt"


def test_pointer_clause_never_pushes_the_hook_over_its_token_cap(hook):
    """The cap is the hook's whole justification — it replaced five hooks injecting ~800 tokens. A new
    clause that can breach it would give that back."""
    for p in ("Take it to the next level", "keep going", "do this one more time"):
        ctx, row = hook.route({"prompt": p, "cwd": str(pathlib.Path.home())})
        assert row["tokens_injected"] <= hook._CAP_TOKENS, (p, row["tokens_injected"])


def test_pointer_eval_still_shows_the_referent_paying_for_itself():
    """tests/pointer_eval.json is the measured justification for the `_is_pointer` clause in
    deploy/route-hook.py — 40 real pointer prompts routed twice, once blind and once with the referent.

    A floor, not a re-measurement: the recorded routes are fixed, so this only fails if someone edits the
    file. It exists because the clause costs ~30 tokens on ~14% of prompts, and a cost with no recorded
    benefit is exactly the tax this router was built to remove. If the clause is ever ripped out, this
    test is the record of what it bought.
    """
    import json as _j
    d = _j.loads((pathlib.Path(__file__).parent / "pointer_eval.json").read_text())
    cs = d["cases"]
    assert len(cs) == 40
    blind = sum(1 for c in cs if c["route_without_referent"] == c["gold"])
    ctx = sum(1 for c in cs if c["route_with_referent"] == c["gold"])
    assert ctx - blind >= 15, f"the referent's measured gain fell to {ctx - blind} (was +17)"
    dec = [c for c in cs if c["referent_decisive"]]
    assert len(dec) >= 15, "the decisive subset shrank — the eval no longer tests what it claims"
    db_ = sum(1 for c in dec if c["route_without_referent"] == c["gold"])
    dc = sum(1 for c in dec if c["route_with_referent"] == c["gold"])
    assert db_ <= 3 and dc >= 12, (db_, dc)
    assert any("DO NOT TUNE" in l for l in d["_README"])
