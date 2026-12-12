"""Ambient brain CLI.

Subcommands (built out per milestone):
  brain --init   initialise the encrypted store and exit (M0)
  brain          run the ingest + engine service loop (M2+)
  mcp            run the FastMCP stdio server (M5)
  auth <prov>    run a connector OAuth flow (M3)
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

from ambient import __version__


def _cmd_brain(args: argparse.Namespace) -> int:
    from ambient.store import db

    if args.init:
        status = db.init()
        print(json.dumps(status, indent=2))
        if not status["vec_enabled"]:
            print(
                "note: sqlite-vec not loaded — vector search disabled "
                "(FTS keyword search still works).",
                file=sys.stderr,
            )
        return 0

    # Service loop: ensure schema, then tail the spool + resolve entities.
    import signal
    import threading
    import time

    from ambient.config import Settings
    from ambient.engine import daily_stats as stats_engine
    from ambient.engine import embed as embed_engine
    from ambient.engine import learn as learn_engine
    from ambient.engine import resolve as resolve_engine
    from ambient.engine import retention as retention_engine
    from ambient.engine import sessions as sessions_engine
    from ambient.engine import triggers as trigger_engine
    from ambient.enrich import claude_code as code_engine
    from ambient.enrich import poller
    from ambient.enrich import voice as voice_engine
    from ambient.ingest.tailer import SpoolTailer
    from ambient.llm import ollama_client
    from ambient.sync import push as push_engine

    from ambient import spoolcrypto

    db.init()
    spoolcrypto.get_or_create_key()  # authoritative creator; the agent reads it
    conn = db.connect()
    tailer = SpoolTailer()
    resolve_engine.seed_from_config(conn)

    # Surfacing API in a daemon thread so the Swift menubar can reach the brain.
    import uvicorn

    from ambient.config import SURFACE_HOST, SURFACE_PORT

    server = uvicorn.Server(uvicorn.Config(
        "ambient.surface.api:app", host=SURFACE_HOST, port=SURFACE_PORT,
        log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    print(f"brain: surface API on http://{SURFACE_HOST}:{SURFACE_PORT}", file=sys.stderr)

    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    if poller.any_configured():
        print(f"brain: calendar pollers active {poller.status()}", file=sys.stderr)
    print("brain: tailing spool + resolving (Ctrl-C to stop)…", file=sys.stderr)
    next_poll = 0.0
    next_purge = 0.0
    next_sync = 0.0
    next_predict = 0.0
    next_resolve = 0.0
    next_session = 0.0
    next_meeting = 0.0
    next_code = 0.0
    next_embed = 0.0
    next_voice = 0.0
    next_comms = 0.0
    next_style = 0.0
    next_goals = 0.0     # The Flower F3: mine self-proposed goals into the approval inbox on a cadence
    next_bloom = 0.0     # The Flower F2 fallback: size fresh session tails + propose bloom candidates on a cadence
    next_extract = 0.0   # Drive-extract: mine new transcripts into drive_episodes (closes the gate loop + freshens corpus)
    # FP2: wait one full interval before the FIRST dispatch. Initialising to 0.0
    # made every brain restart fire dispatch immediately (monotonic() >= 0.0),
    # flushing all pending catches to kanban before the user could review.
    _hermes_boot = Settings.load()
    next_hermes = time.monotonic() + _hermes_boot.hermes_dispatch_interval
    # P1/P2: track the previous enable-state + interval so we can detect the
    # False->True enable edge (re-arm one interval out instead of dumping the
    # backlog) and interval changes (re-arm cleanly) — see dispatcher.rearm_next_hermes.
    prev_hermes_dispatch = _hermes_boot.hermes_dispatch
    prev_hermes_interval = _hermes_boot.hermes_dispatch_interval
    # FP6: track pause-state too — a pause->resume edge must re-arm one interval
    # out (same review-window guard as the enable edge), else a long pause leaves
    # next_hermes in the past and the backlog flushes the instant capture resumes.
    prev_hermes_paused = _hermes_boot.paused
    # FP5: circuit breaker — count consecutive dispatch failures and auto-disable
    # after HERMES_MAX_FAILURES so a broken hermes CLI can't retry forever.
    hermes_failures = 0
    HERMES_MAX_FAILURES = 5
    try:
        while not stop.is_set():
            # True pause: when paused, skip every heat-maker (ingest, embeddings,
            # labeling, catch scoring) so the machine goes quiet. Calendar poll +
            # snapshot stay (read-only, negligible).
            paused = Settings.load().paused
            if not paused:
                tailer.process_available(conn)
            # Refresh the curated feed every ~5 min: always write a LOCAL snapshot
            # (so the local dashboard works offline) + push to the cloud if opted in.
            if time.monotonic() >= next_sync:
                from ambient.config import paths
                from ambient.sync.feed import build_feed

                try:
                    snap = build_feed(conn)
                    (paths().data_dir / "snapshot.json").write_text(json.dumps(snap))
                except Exception as exc:  # noqa: BLE001
                    print(f"snapshot write failed: {exc}", file=sys.stderr)
                if push_engine.configured():
                    push_engine.push(conn)
                next_sync = time.monotonic() + 300
            # Poll calendars on their own cadence (default 5 min).
            if time.monotonic() >= next_poll:
                poller.poll_all(conn)
                ollama_client.reset_cache()  # re-detect Ollama coming online
                next_poll = time.monotonic() + args.poll_interval
            # Enforce retention + re-tune triggers from outcomes once a day.
            if time.monotonic() >= next_purge:
                retention_engine.purge(conn, Settings.load())
                learn_engine.update_tuning(conn)
                next_purge = time.monotonic() + 86400
            # Rules every tick (cheap); bounded LLM entity-proposal every ~20s so
            # it doesn't block the loop.
            if not paused:
                resolve_engine.resolve_pending(conn, use_llm=False)
            if not paused and time.monotonic() >= next_resolve:
                resolve_engine.resolve_pending(
                    conn, use_llm=ollama_client.available(), llm_budget=4)
                next_resolve = time.monotonic() + 60
            # Embed on a throttled cadence (NOT every tick) so Ollama isn't hammered
            # continuously — the main fix for the "Mac runs hot" issue.
            if not paused and time.monotonic() >= next_embed:
                embed_engine.embed_pending(conn, limit=100)
                embed_engine.embed_voice_pending(conn, limit=100)  # hybrid recall corpus
                next_embed = time.monotonic() + 60
            if not paused:
                for cid in trigger_engine.scan(conn):
                    print(f"catch: {cid}", file=sys.stderr)
            # Pre-meeting prep — check ~every 60s so it fires before meetings start.
            if not paused and time.monotonic() >= next_meeting:
                for cid in trigger_engine.scan_meetings(conn):
                    print(f"catch: {cid}", file=sys.stderr)
                next_meeting = time.monotonic() + 60
            # Build + label activity sessions (behavioral model). Throttled to ~90s
            # with a smaller LLM budget so the 8B model runs in short bursts, not
            # continuously (heat reduction).
            if not paused and time.monotonic() >= next_session:
                sessions_engine.build_sessions(conn)
                sessions_engine.label_sessions(
                    conn, use_llm=ollama_client.available(), budget=4)
                sessions_engine.backfill_categories(conn, limit=500)
                next_session = time.monotonic() + 90
            # Ingest Claude Code transcripts (build signal) every ~5 min; capped
            # per pass so the 492MB backlog catches up over time without stalling.
            if not paused and time.monotonic() >= next_code:
                n = code_engine.ingest(conn)
                if n:
                    print(f"code_sessions: +{n}", file=sys.stderr)
                next_code = time.monotonic() + 300
            # Mine grounded driving-style candidates (model-free) every ~30 min and enqueue
            # them for /style-review. Detection ONLY — phrasing + promotion stay human-gated
            # and interactive, so nothing here calls a model or writes to a home. Best-effort:
            # a failure is logged and never breaks the loop.
            if not paused and time.monotonic() >= next_style:
                try:
                    from ambient.drive import mine as style_mine
                    ids = style_mine.propose(conn)
                    if ids:
                        print(f"style_candidates: +{len(ids)}", file=sys.stderr)
                except Exception as exc:  # noqa: BLE001
                    print(f"style mine failed: {exc}", file=sys.stderr)
                next_style = time.monotonic() + 1800
            # Refresh the voice corpus (git/shell/docs/messages/browser) every ~6h so
            # retrieval stays current with your latest work.
            if not paused and time.monotonic() >= next_voice:
                try:
                    voice_engine.backfill_all(conn)
                except Exception as exc:  # noqa: BLE001
                    print(f"voice backfill failed: {exc}", file=sys.stderr)
                next_voice = time.monotonic() + 21600
            # Comms metadata (who-owes-a-reply) every ~6h — ONLY when opted in. With
            # comms_radar off, chat.db/Mail/Contacts are never read.
            if (not paused and Settings.load().comms_radar
                    and time.monotonic() >= next_comms):
                try:
                    from ambient.enrich import comms as comms_engine
                    comms_engine.backfill_all(conn)
                except Exception as exc:  # noqa: BLE001
                    print(f"comms backfill failed: {exc}", file=sys.stderr)
                next_comms = time.monotonic() + 21600
            # Predictive triggers + daily scorecard + expire stale every ~10 min.
            if not paused and time.monotonic() >= next_predict:
                stats_engine.compute_for_day(conn)  # refresh today's scorecard
                # One-time self-heal: rows written before deep work was measured over
                # work stretches hold the old, much smaller semantics. Left alone they
                # blend two meanings into one trend. No-op once every row is fresh.
                try:
                    n = stats_engine.recompute_stale(conn)
                    if n:
                        print(f"daily_stats: recomputed {n} stale row(s)",
                              file=sys.stderr)
                except Exception as exc:  # noqa: BLE001
                    print(f"stats recompute failed: {exc}", file=sys.stderr)
                for cid in trigger_engine.scan_periodic(conn):
                    print(f"catch: {cid}", file=sys.stderr)
                learn_engine.expire_catches(conn)
                # Autonomy ladder: AFTER catches are produced + expired, let the twin
                # perform the internal actions it has EARNED (no-op at ceiling 0 / disabled).
                settings = Settings.load()
                if not paused and settings.autonomy_enabled:
                    from ambient.engine import autonomy as autonomy_engine
                    acted = autonomy_engine.run_pass(conn, settings)
                    if acted:
                        print(f"autonomy: {len(acted)} action(s) "
                              f"{[a['action'] for a in acted]}", file=sys.stderr)
                # Deeper-Dream autopilot: self-firing housekeeping — unify dead-ends into the capability archive
                # + learn per-class trust from the real autonomy_log (feeds action_autonomy / reversibility) +
                # queue rubric proposals for the brief. Fail-open: a failure here must never disturb the tick.
                if not paused:
                    try:
                        from ambient.engine import autopilot as autopilot_engine
                        m = autopilot_engine.maintain(conn)
                        if m.get("dead_ends_synced") or m.get("outcomes_reconciled"):
                            print(f"autopilot: {m.get('dead_ends_synced')} dead-ends synced, "
                                  f"{m.get('outcomes_reconciled')} outcomes learned", file=sys.stderr)
                    except Exception as exc:  # noqa: BLE001
                        print(f"autopilot failed: {exc}", file=sys.stderr)
                next_predict = time.monotonic() + 600
            # The Flower F3: mine self-proposed goals into the approval inbox on its own cadence. Deposit-only —
            # it fills goal_inbox with candidates for the user to approve (approval is authority-token-gated), adding NO
            # autonomy. Fail-open: a proposer failure must never disturb the tick.
            _goals_settings = Settings.load()
            if not paused and _goals_settings.goal_proposer and time.monotonic() >= next_goals:
                try:
                    from ambient.engine import propose_goals as _pg
                    pr = _pg.propose(conn)
                    _n = sum(v for v in pr.get("proposed", {}).values() if isinstance(v, int))
                    if _n:
                        print(f"goal-proposer: {_n} candidate goal(s) queued for approval", file=sys.stderr)
                except Exception as exc:  # noqa: BLE001
                    print(f"goal-proposer failed: {exc}", file=sys.stderr)
                next_goals = time.monotonic() + _goals_settings.goal_proposer_interval
            # The Flower F2 AMBIENT FALLBACK bloom decider: on its own cadence, size the LATEST decision point
            # of freshly-changed session tails (engine.next_bloom — no historical walk, budget-capped
            # should_bloom calls) and PROPOSE (never dispatch) a goal_inbox candidate for the user to approve on
            # bud/full. Deposit-only, adding NO autonomy — mirrors next_goals above. Off by default. Fail-open:
            # a scan/sizing/propose failure must never disturb the tick.
            _bloom_settings = Settings.load()
            if (not paused and _bloom_settings.flower_fallback_bloom
                    and time.monotonic() >= next_bloom):
                try:
                    from ambient.engine import next_bloom as _nb
                    br = _nb.run_pass(conn)
                    if br.get("proposed"):
                        print(f"flower-fallback: {br['proposed']} bloom candidate(s) queued for approval",
                              file=sys.stderr)
                except Exception as exc:  # noqa: BLE001
                    print(f"flower-fallback bloom failed: {exc}", file=sys.stderr)
                next_bloom = time.monotonic() + _bloom_settings.flower_fallback_bloom_interval
            # Drive-extract on a cadence: mine NEW Claude Code transcripts into drive_episodes. This is what CLOSES
            # the Standard-gate loop — `flagged` auto-derives from the ⚠…redline marker in the prior turn, so
            # redline.gate_eval only accrues precision/recall once mining runs; until now extract had no daemon caller
            # (manual CLI only), so the corpus went stale and the gate stayed open-loop. Internal-only (writes
            # episodes, NO autonomy). BUDGETED: a small per-tick file cap bounds qwen enrichment; incremental
            # (known_keys dedup) so only new transcripts are touched. Fail-open — a mining failure never disturbs the tick.
            _extract_settings = Settings.load()
            if (not paused and _extract_settings.drive_extract
                    and time.monotonic() >= next_extract):
                try:
                    from ambient.judgment import extract as _dx
                    xr = _dx.extract(conn, limit_files=_extract_settings.drive_extract_files)
                    if xr.get("written"):
                        print(f"drive-extract: {xr['written']} new episode(s) mined", file=sys.stderr)
                except Exception as exc:  # noqa: BLE001
                    print(f"drive-extract failed: {exc}", file=sys.stderr)
                next_extract = time.monotonic() + _extract_settings.drive_extract_interval
            # Hermes dispatch: route actionable catches to kanban for execution.
            # FP4: runs on its OWN cadence (hermes_dispatch_interval) at the loop's
            # top level — NOT nested in the 10-min next_predict block, which used to
            # silently cap dispatch at once per 10 min regardless of the setting.
            hermes_settings = Settings.load()
            from ambient.hermes import dispatcher as hermes_dispatcher
            # P1/P2/FP6: re-arm the timer on the enable edge, the pause->resume
            # edge, or an interval change BEFORE the due-check, so dispatch becoming
            # ACTIVE at runtime waits one interval instead of flushing the whole
            # backlog against a stale (past) deadline.
            next_hermes = hermes_dispatcher.rearm_next_hermes(
                time.monotonic(), next_hermes,
                was_enabled=prev_hermes_dispatch,
                enabled=hermes_settings.hermes_dispatch,
                prev_interval=prev_hermes_interval,
                interval=hermes_settings.hermes_dispatch_interval,
                was_paused=prev_hermes_paused,
                paused=paused)
            prev_hermes_dispatch = hermes_settings.hermes_dispatch
            prev_hermes_interval = hermes_settings.hermes_dispatch_interval
            prev_hermes_paused = paused
            if (not paused and hermes_settings.hermes_dispatch
                    and time.monotonic() >= next_hermes):
                try:
                    dispatched = hermes_dispatcher.dispatch_pending(conn, limit=10)
                    ok = [d for d in dispatched if d.get("ok")] if dispatched else []
                    if ok:
                        print(f"hermes: dispatched {len(ok)} catch(es) to kanban",
                              file=sys.stderr)
                    # FP4: per-catch failure counting — a single success no longer
                    # masks a DEGRADED hermes; the counter resets ONLY on a fully
                    # clean sweep, and an empty queue leaves it untouched.
                    hermes_failures = hermes_dispatcher.count_failures(
                        hermes_failures, dispatched)
                    if dispatched and not [d for d in dispatched if not d.get("ok")]:
                        hermes_dispatcher.clear_breaker_trip()  # healthy again
                except Exception as exc:
                    hermes_failures += 1
                    print(f"hermes dispatch error: {exc}", file=sys.stderr)
                # FP5: trip the breaker — persist hermes_dispatch=False so it stays
                # off across restarts until the user runs 'ambient config --hermes-on'.
                if hermes_failures >= HERMES_MAX_FAILURES:
                    # P4: targeted single-field write (NOT hermes_settings.save(),
                    # which serialises the whole object and would clobber a
                    # concurrent config edit — e.g. The user's --pause).
                    from ambient.config import update_field
                    update_field("hermes_dispatch", False)
                    # Per-catch count (count_failures), so this can be reached by
                    # one bad sweep of >=5 failing catches or several degraded ones.
                    reason = (f"{hermes_failures} dispatch failure(s) "
                              f"(threshold {HERMES_MAX_FAILURES})")
                    hermes_dispatcher.record_breaker_trip(reason)  # P3c: tell the user
                    hermes_failures = 0
                    prev_hermes_dispatch = False  # keep the enable-edge detector honest
                    print(f"hermes: {reason} — auto-disabling dispatch; re-enable "
                          "with 'ambient config --hermes-on'", file=sys.stderr)
                next_hermes = time.monotonic() + hermes_settings.hermes_dispatch_interval
            stop.wait(args.interval)
    finally:
        conn.close()
    print("brain: stopped", file=sys.stderr)
    return 0


def _cmd_resolve(args: argparse.Namespace) -> int:
    """Seed entities and run a resolution pass (optionally LLM-assisted)."""
    from ambient.engine import resolve as resolve_engine
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        seeded = resolve_engine.seed_from_config(conn)
        resolved = resolve_engine.resolve_pending(conn, use_llm=args.llm)
        print(json.dumps({"seeded": seeded, "resolved": resolved, "llm": args.llm}))
    finally:
        conn.close()
    return 0


def _cmd_ingest_file(args: argparse.Namespace) -> int:
    """Dev helper: ingest an NDJSON file directly (the real tailer lands in M2)."""
    from ambient.ingest.normalize import NormalizeError, normalize
    from ambient.store import db, events

    conn = db.connect()
    inserted = skipped = bad = 0
    try:
        with open(args.path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = normalize(json.loads(line))
                except (json.JSONDecodeError, NormalizeError) as e:
                    bad += 1
                    print(f"skip bad line: {e}", file=sys.stderr)
                    continue
                if events.insert_event(conn, ev):
                    inserted += 1
                else:
                    skipped += 1
    finally:
        conn.close()
    print(json.dumps({"inserted": inserted, "duplicates": skipped, "bad": bad}))
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    from ambient.mcp.server import run

    run(http=args.http, host=args.host, port=args.port, issuer=args.issuer)
    return 0


def _cmd_auth(args: argparse.Namespace) -> int:
    from ambient.store import db

    db.init()
    if args.provider == "ms":
        if not args.client_id or not args.tenant:
            print("ms auth needs --client-id and --tenant", file=sys.stderr)
            return 2
        from ambient.enrich import ms_graph

        ms_graph.authenticate(args.client_id, args.tenant)
        print("Microsoft 365 calendar connected (read-only).")
    elif args.provider == "google":
        from ambient.enrich import google_cal

        google_cal.authenticate()
        print("Google Calendar connected (read-only).")
    return 0


def _cmd_poll(args: argparse.Namespace) -> int:
    from ambient.enrich import poller
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        print(json.dumps({"status": poller.status(), "polled": poller.poll_all(conn)}))
    finally:
        conn.close()
    return 0


def _cmd_config(args: argparse.Namespace) -> int:
    from dataclasses import asdict

    from ambient.config import Settings

    s = Settings.load()
    changed = False
    if args.pause:
        s.paused = True; changed = True
    if args.resume:
        s.paused = False; changed = True
    if args.deny and args.deny not in s.denylist_bundles:
        s.denylist_bundles.append(args.deny); changed = True
    if args.allow and args.allow in s.denylist_bundles:
        s.denylist_bundles.remove(args.allow); changed = True
    if args.redaction:
        s.redaction = True; changed = True
    if args.no_redaction:
        s.redaction = False; changed = True
    if args.autonomy_on:
        s.autonomy_enabled = True; changed = True
    if args.autonomy_off:
        s.autonomy_enabled = False; changed = True
    if args.autonomy_ceiling is not None:
        s.autonomy_ceiling = max(0, min(3, args.autonomy_ceiling)); changed = True
    if args.relationships_on:
        s.relationship_radar = True; changed = True
    if args.relationships_off:
        s.relationship_radar = False; changed = True
    if args.comms_on:
        s.comms_radar = True; changed = True
    if args.comms_off:
        s.comms_radar = False; changed = True
    if args.hermes_on:
        s.hermes_dispatch = True; changed = True
    if args.hermes_off:
        s.hermes_dispatch = False; changed = True
    if args.hermes_interval is not None:
        s.hermes_dispatch_interval = max(10, args.hermes_interval); changed = True
    if changed:
        s.save()
    print(json.dumps(asdict(s), indent=2))
    return 0


def _cmd_hermes_dispatch(args: argparse.Namespace) -> int:
    from ambient.hermes import dispatcher
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        if args.dry_run:
            candidates = dispatcher.dry_run(conn)
            print(json.dumps(candidates, indent=2))
        else:
            dispatched = dispatcher.dispatch_pending(conn)
            print(json.dumps(dispatched, indent=2))
    finally:
        conn.close()
    return 0


def _cmd_autonomy(args: argparse.Namespace) -> int:
    from ambient.engine import autonomy
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        if args.undo is not None:
            ok = autonomy.undo(conn, args.undo)
            print(json.dumps({"undone": ok, "log_id": args.undo}, indent=2))
        else:
            print(json.dumps(autonomy.summary(conn), indent=2))
    finally:
        conn.close()
    return 0


def _cmd_secure(args: argparse.Namespace) -> int:
    from ambient.config import paths
    from ambient.store import crypto, db

    if not crypto.available():
        print(
            "SQLCipher not available in this environment — staying on FileVault.\n"
            "(No prebuilt wheel for CPython 3.12 / macOS arm64; install a working\n"
            "sqlcipher3 to enable whole-DB encryption.)",
            file=sys.stderr,
        )
        return 1
    if args.status:
        print(json.dumps({"available": True, "key_present": crypto.key_present(),
                          "active": db.encryption_enabled()}))
        return 0
    db_path = str(paths().db_path)
    if args.decrypt:
        crypto.decrypt_db(db_path)
        print("Database decrypted (key removed).")
    else:
        print("Stop the brain first (make uninstall-agents) to avoid open-DB races.",
              file=sys.stderr)
        crypto.encrypt_db(db_path)
        print("Database encrypted; key stored in Keychain.")
    return 0


def _cmd_bloom_size(args: argparse.Namespace) -> int:
    """Size the bloom for an incoming intent (The Flower, F2) — none|bud|full. The bloom-hook calls this on every
    prompt; it must be fast + never raise (the sensor is heuristic + fail-safe)."""
    import json as _json

    from ambient.engine import substance

    try:
        from ambient.store import db
        conn = db.connect()
    except Exception:  # noqa: BLE001 — grounding is optional; the heuristic stands alone
        conn = None
    try:
        out = substance.size(args.text, conn)
    except Exception:  # noqa: BLE001 — a sensor failure must never bloom (default-deny) nor break the prompt path
        out = {"size": "none", "why": ["sensor-error"], "score": 0}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
    print(_json.dumps(out) if args.json else out["size"])
    return 0


def _cmd_authority_token(args: argparse.Namespace) -> int:
    """Establish / reveal / rotate the privileged authority token that gates self-rewrite designation + the outward
    actuator allowlist. Default-deny: without it, those perimeter acts are refused."""
    from ambient import authority

    if args.rotate:
        tok = authority.rotate()
        print("Authority token ROTATED — the previous token is now invalid.")
        print(tok)
    else:
        tok = authority.ensure_token()
        if args.show:
            print(tok)
        else:
            print(f"Authority token is set at {authority.token_path()} (0600).")
            print("Re-run with --show to reveal it, or --rotate to replace it.")
    return 0


def _cmd_wipe(args: argparse.Namespace) -> int:
    from ambient import spoolcrypto
    from ambient.config import paths
    from ambient.engine import wipe
    from ambient.store import db

    db.init()
    conn = db.connect()
    p = paths()
    try:
        result = wipe.wipe_data(conn, p)
    finally:
        conn.close()
    if args.all:  # full nuke: also drop settings + the spool key
        for f in (p.config_path, spoolcrypto.key_path(p)):
            f.unlink(missing_ok=True)
        result["config_and_key_removed"] = True
    print(json.dumps(result))
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT ts, tool, summary FROM mcp_audit ORDER BY ts DESC LIMIT ?",
            (args.limit,),
        ).fetchall()
    finally:
        conn.close()
    for r in rows:
        print(f"{r['ts']}  {r['tool']:<24} {r['summary'] or ''}")
    if not rows:
        print("(no MCP access recorded yet)")
    return 0


def _cmd_sync(args: argparse.Namespace) -> int:
    from ambient.config import Settings
    from ambient.enrich import tokens
    from ambient.store import db
    from ambient.sync import push as push_mod

    db.init()
    s = Settings.load()
    if args.enable or args.disable:
        s.sync_enabled = bool(args.enable)
        if args.url:
            s.sync_url = args.url
        s.save()
        if args.token:
            tokens.save(push_mod.TOKEN_ACCOUNT, args.token)
        print(json.dumps({"sync_enabled": s.sync_enabled, "url": s.sync_url}))
        return 0
    if args.now:
        conn = db.connect()
        try:
            print(json.dumps(push_mod.push(conn)))
        finally:
            conn.close()
        return 0
    print(json.dumps({"sync_enabled": s.sync_enabled, "url": s.sync_url,
                      "configured": push_mod.configured()}))
    return 0


def _cmd_learn(args: argparse.Namespace) -> int:
    from ambient.engine import learn
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        if args.retune:
            learn.expire_catches(conn)
            learn.update_tuning(conn)
        print(json.dumps(learn.summary(conn), indent=2))
    finally:
        conn.close()
    return 0


def _cmd_distill_status(args: argparse.Namespace) -> int:
    from ambient.engine import learn
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        print(json.dumps(learn.distill_summary(conn), indent=2))
    finally:
        conn.close()
    return 0


def _cmd_twin_eval(args: argparse.Namespace) -> int:
    from ambient.engine import twineval
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        print(json.dumps(twineval.run(conn), indent=2))
    finally:
        conn.close()
    return 0


def _cmd_drive_reward(args: argparse.Namespace) -> int:
    from ambient.drive import labels, reward
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        if args.eval_only:
            out = {"eval": reward.get_model(conn).get("eval", {}),
                   "promoted": reward.is_promoted(conn), "labels": labels.summary(conn)}
        else:
            out = reward.train(conn)
            out["labels"] = labels.summary(conn)
        print(json.dumps(out, indent=2))
    finally:
        conn.close()
    return 0


def _cmd_outcome_train(args: argparse.Namespace) -> int:
    from ambient.drive import outcome
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        print(json.dumps(outcome.train(conn), indent=2))
    finally:
        conn.close()
    return 0


def _cmd_endorse_train(args: argparse.Namespace) -> int:
    from ambient.drive import endorse
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        print(json.dumps(endorse.train(conn), indent=2))
    finally:
        conn.close()
    return 0


def _cmd_drive_extract(args: argparse.Namespace) -> int:
    from ambient.judgment import extract
    from ambient.store import db, episodes

    db.init()
    conn = db.connect()
    try:
        if args.sample:
            for e in episodes.sample(conn, n=args.sample):
                print(json.dumps({k: e.get(k) for k in
                                  ("source", "action_class", "situation", "user_action", "principle")},
                                 indent=2, ensure_ascii=False))
            return 0
        print(json.dumps(extract.extract(conn, limit_files=args.files,
                                         enrich=not args.no_enrich), indent=2))
    finally:
        conn.close()
    return 0


def _cmd_drive_eval(args: argparse.Namespace) -> int:
    from ambient.drive import predict
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        print(json.dumps(predict.eval(conn, k=args.k), indent=2))
    finally:
        conn.close()
    return 0


def _cmd_redline_eval(args: argparse.Namespace) -> int:
    from ambient.engine import redline
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        print(json.dumps(redline.gate_eval(conn), indent=2))
    finally:
        conn.close()
    return 0


def _cmd_seal_oracle(args: argparse.Namespace) -> int:
    """THE SEAL RITUAL (Pillar 5). Pin a ground-truth acceptance oracle for a capability — its exact content hash
    and its AUTHOR — BEFORE any candidate runs. Until a capability has been sealed, `promote_gate.admit` refuses
    everything for it, which is correct and is also why nothing has ever been admitted: `sealed_oracle` was an empty
    table nobody had ever written to. This command is the privileged, deliberate, human act that fills it.

    The author defaults to the invoking user, NOT to whatever is being judged — an oracle you did not author is the
    entire point (a candidate that writes its own judge weakens it until it passes).
    """
    import getpass
    import os

    from ambient.store import db, oracle

    path = os.path.expanduser(args.oracle_file)
    if not os.path.isfile(path):
        print(f"error: no oracle file at {path}", file=sys.stderr)
        return 2
    content = open(path, encoding="utf-8").read()
    if not content.strip():
        print(f"error: {path} is empty — an empty oracle passes everything (refusing to seal)", file=sys.stderr)
        return 2

    # oracle_ref is what a trusted reader will re-read at admit time. Store it repo-relative when --repo is given
    # (so the seal survives a worktree/clone), else absolute.
    ref = os.path.abspath(path)
    if args.repo:
        repo = os.path.abspath(os.path.expanduser(args.repo))
        if os.path.commonpath([ref, repo]) == repo:
            ref = os.path.relpath(ref, repo)

    author = (args.author or getpass.getuser()).strip()
    db.init()
    conn = db.connect()
    try:
        oracle.ensure(conn)                     # the table may never have existed on this DB — create it now
        rec = oracle.seal(conn, args.capability, ref, author, content, args.notes)
        conn.commit()
    finally:
        conn.close()
    print(json.dumps({**rec, "bytes": len(content),
                      "note": "sealed. promote_gate.admit will now re-read this ref and refuse the promotion if "
                              "its content hash ever differs, or if the candidate's author matches "
                              f"{author!r}."}, indent=2))
    return 0


def _flower_merge_cmd(item: dict, repo: str) -> str:
    """The EXACT command that promotes this item. Printed verbatim so it can be pasted, not reconstructed."""
    author = (item.get("built_by") or "").strip()
    return (f"bin/flower-merge {item['item_id']} --repo {repo}"
            + (f" --candidate-author {author}" if author else "")
            + "   # add --dry-run first")


def _seal_oracle_cmd(item: dict, repo: str) -> str:
    """The EXACT command that unblocks an item whose capability was never sealed — the REAL blocker, and the
    one thing nothing in this stack has ever told him."""
    return (f"ambient seal-oracle --capability {item['capability']} "
            f"--oracle-file <path/to/the/test/that/judges/it> --repo {repo}")


def _cmd_flower_ready(args: argparse.Namespace) -> int:
    """What is one command away from being promoted — and what is stuck behind a MISSING SEAL.

    `bin/flower-merge` is the only code that can promote a flower item and, until this command existed, nothing
    on the machine named it: a verified item could sit `done` forever with no surface saying so. Read-only.
    """
    import os

    from ambient.engine import loop as loop_engine
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        buckets = loop_engine.merge_ready(conn, getattr(args, "run", None))
    finally:
        conn.close()
    repo = args.repo or os.getcwd()

    if getattr(args, "json", False):
        print(json.dumps(buckets, indent=2))
        return 0

    ready, sealless = buckets["merge_ready"], buckets["blocked_on_seal"]
    if not ready and not sealless:
        print("(nothing merge-ready and nothing blocked on a seal)")
    for it in ready:
        print(f"MERGE-READY  #{it['item_id']:<4} [{it['run_id']}] {it['title'][:60]}")
        print(f"             capability={it['capability']}  oracle={it.get('oracle_ref')}  "
              f"branch={it.get('branch')}")
        print(f"             $ {_flower_merge_cmd(it, repo)}")
    for it in sealless:
        print(f"NEEDS-SEAL   #{it['item_id']:<4} [{it['run_id']}] {it['title'][:60]}")
        print(f"             capability={it['capability']} has NO sealed oracle — THIS is the blocker, "
              "not the merge")
        print(f"             $ {_seal_oracle_cmd(it, repo)}")
    # the honest denominator: done items that can never merge at all, and why
    n_ng, n_nc, n_m = (len(buckets["not_grounded"]), len(buckets["no_capability"]), len(buckets["merged"]))
    print(f"\n{len(ready)} merge-ready · {len(sealless)} blocked on a seal · {n_m} already merged · "
          f"{n_ng} done-but-not-execution-grounded · {n_nc} done-but-no-capability "
          "(the last two can never merge — they predate the verification spine)")
    return 0


def _cmd_flower_triage(args: argparse.Namespace) -> int:
    """Mark abandoned `pending` work-items dead. DRY RUN by default — `--apply` is required to write."""
    from ambient.engine import loop as loop_engine
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        res = loop_engine.triage_stale(conn, args.older_than_days, apply=bool(args.apply),
                                       run_id=getattr(args, "run", None))
    finally:
        conn.close()
    if getattr(args, "json", False):
        print(json.dumps(res, indent=2))
        return 0
    verb = "MARKED DEAD" if res["applied"] else "would mark dead"
    if not res["count"]:
        print(f"(no pending work-item idle >= {res['older_than_days']}d)")
        return 0
    by_run: dict[str, list] = {}
    for it in res["items"]:
        by_run.setdefault(it["run_id"], []).append(it)
    for run_id, its in by_run.items():
        print(f"[{run_id}] {len(its)} item(s):")
        for it in its:
            print(f"   #{it['item_id']:<4} idle {it['idle_days']:>3}d  {it['title'][:64]}")
    print(f"\n{res['count']} item(s) {verb} — {res['note']}")
    return 0


def _cmd_standard(args: argparse.Namespace) -> int:
    """Print the user's STANDARD — the redline (floor) + ceiling (go-bigger) patterns — for any tool to
    verify against. The shared substrate: cub's reviewer + keel's gate + anything with a shell call this.
    Deterministic (prints the PATTERNS; the consumer's own LLM does the judging)."""
    from ambient.engine import ceiling, objective, redline
    from ambient.store import db

    # --check DIFF: evaluate the DETERMINISTIC objective-floor tier against a diff and return (LAW 1: these
    # are machine-anchored auto-fails, not LLM judgment). Read from a file path or '-' for stdin.
    if getattr(args, "check", None):
        import sys
        src = args.check
        diff = sys.stdin.read() if src == "-" else open(src, encoding="utf-8", errors="replace").read()
        print(objective.check_text(diff))
        return 0

    db.init()
    conn = db.connect()
    try:
        floor = redline.digest_text(conn)
        ceil = ceiling.digest_text(conn)
        print("=== THE USER'S STANDARD — hold this work to it (floor + ceiling) ===\n")
        print("## FLOOR — would the user REDLINE this? (reject a match; a redline → the work is NOT done)")
        print(floor or "  (no redline patterns yet)")
        print("\n## FLOOR (objective) — deterministic auto-fails (no judgment needed)")
        print("Run `ambient standard --check <diff>` (or pipe `git diff | ... --check -`) to evaluate these\n"
              "against the actual diff: oracle-weakened (a grader path lost an assertion/test) and\n"
              "placeholder-added (a TODO/stub/NotImplementedError at 'done'). A hit = fail unless justified.")
        print("\n## CEILING — did you go BIG ENOUGH? (a gap → the work is timid, revise to go bigger)")
        print(ceil or "  (no under-executed frontier move right now)")
        print("\nHow to judge: a FLOOR match = fail; a CEILING gap (safe/small when a frontier move he "
              "endorses was available, esp. a wider fan-out) = revise/go-bigger. Only genuine matches.")
    finally:
        conn.close()
    return 0


def _cmd_friction_scan(args: argparse.Namespace) -> int:
    from ambient.engine import friction
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        cands = friction.scan(conn, limit_files=args.files, top=args.top)
        for c in cands:
            print(f"[{c['kind']:13s}] {c['count']:4d}x ~{c['est_minutes']:5.1f}min  "
                  f"{c['pattern_text'][:60]}  → {c['suggested_fix'][:60]}")
    finally:
        conn.close()
    return 0


def _cmd_violations_scan(args: argparse.Namespace) -> int:
    """LAW 6 — surface principles the redline gate keeps failing to prevent (recurring gate-failed
    violations), ranked; mechanizable ones (promotable to a hook) lead. Detect + surface only; a `promote`
    verdict (via MCP) routes to a supervised /plan hook build. Nothing auto-generates a hook."""
    import json as _json

    from ambient.engine import violations
    from ambient.store import db, violations as vstore

    db.init()
    conn = db.connect()
    try:
        violations.scan(conn, min_count=args.min_count, top=args.top)
        open_cands = vstore.list_open(conn, limit=args.top)          # un-reviewed candidates only
        if getattr(args, "json", False):
            print(_json.dumps([{"principle_id": c["principle_id"], "principle_text": c["principle_text"],
                                "count": c["count"], "mechanizable": bool(c["mechanizable"]),
                                "hook_kind": c["hook_kind"]} for c in open_cands]))
            return 0
        if not open_cands:
            print("(no recurring violations awaiting a promote|no verdict)")
        for c in open_cands:
            tag = "HOOK-ABLE" if c["mechanizable"] else "needs-rule"
            print(f"[{tag:9s}] {c['count']:3d}x  score {c['score']:5.1f}  {c['principle_text'][:52]}"
                  + (f"  → {c['hook_kind'][:50]}" if c["hook_kind"] else ""))
    finally:
        conn.close()
    return 0


def _cmd_dead_ends(args: argparse.Namespace) -> int:
    """LAW 5 — print approaches already tried for `task` and WHY they failed, so you don't repeat them.
    Auto-populates from abandoned (rebuild/pivot) episodes first, so the store fills itself. --json for hooks."""
    import json as _json
    from ambient.store import db, deadends

    db.init()
    conn = db.connect()
    try:
        fast = getattr(args, "fast", False)             # hook path: pure token recall, no populate, no embed
        if not fast:
            deadends.from_episodes(conn)                # auto-populate, then recall (idempotent)
        hits = deadends.relevant(conn, args.task, limit=args.top, semantic=not fast)
        if getattr(args, "json", False):
            print(_json.dumps([{"approach": h["approach"], "why": h["why_failed"],
                                "fundamental": bool(h["fundamental"])} for h in hits]))
            return 0
        if not hits:
            print("(no relevant dead-ends recorded)")
        for h in hits:
            tag = "FUNDAMENTAL" if h["fundamental"] else "incidental"
            print(f"[{tag:11s}] {h['approach'][:60]}  ✗ {h['why_failed'][:70]}")
    finally:
        conn.close()
    return 0


def _cmd_record_dead_end(args: argparse.Namespace) -> int:
    """LAW 5 — record a failed approach so a future attempt doesn't repeat it. For tools (cub/keel) to feed
    the store on a genuine approach-abandonment via `bin/ambient record-dead-end ...`. why is REQUIRED."""
    import hashlib

    from ambient.store import db, deadends

    # content-hash source_ref so a tool re-recording an identical (task, approach) is a no-op, not a duplicate
    ref = f"{args.source}:{hashlib.sha1((args.task + '|' + args.approach).encode()).hexdigest()[:16]}"
    db.init()
    conn = db.connect()
    try:
        rid = deadends.record(conn, {"task_signature": args.task, "approach": args.approach,
                                     "why_failed": args.why, "fundamental": int(args.fundamental),
                                     "source": args.source, "source_ref": ref})
        print(f"recorded dead-end #{rid}")
    except ValueError as e:
        print(f"not recorded: {e}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0


def _cmd_sharpen(args: argparse.Namespace) -> int:
    """Pillar 4 — show the next deliberate-practice rep (outcome withheld) + the user's calibration trend."""
    import json as _json

    from ambient.engine import sharpen as sharpen_engine
    from ambient.store import db, sharpen

    db.init()
    conn = db.connect()
    try:
        rep = sharpen_engine.next_rep(conn)
        cal = sharpen.calibration(conn)
        if not rep:
            print("(no reps available yet — certify some judgments or let episodes accrue)")
        else:
            p = _json.loads(rep["presented"])
            print(f"REP #{rep['id']}  [{rep['source_kind']}]")
            for k, v in p.items():
                if k != "prompt":
                    print(f"  {k}: {str(v)[:200]}")
            print(f"\n  {p.get('prompt','')}")
            print(f"\n  → answer with:  ambient sharpen-answer {rep['id']} <prediction> --why '...'")
        print(f"\ncalibration: {cal}")
    finally:
        conn.close()
    return 0


def _cmd_sharpen_answer(args: argparse.Namespace) -> int:
    from ambient.store import db, sharpen

    db.init()
    conn = db.connect()
    try:
        res = sharpen.record_answer(conn, args.rep_id, args.prediction, args.why)
        verdict = "✓ matched" if res.get("correct") else "✗ MISMATCH (high-signal — taste drift or old call wrong)"
        print(f"{verdict}  — you predicted {res.get('predicted')!r}, actual was {res.get('actual')!r}")
        print(f"calibration: {sharpen.calibration(conn)}")
    finally:
        conn.close()
    return 0


def _cmd_scout_recall(args: argparse.Namespace) -> int:
    """Generative scouts — print the what-if / alt-path / add-on ideas relevant to `task`. --json for the hook.
    Token-overlap recall (no embed), so it's cheap enough to run on the prompt path."""
    import json as _json
    from ambient.store import db, scout_ideas

    db.init()
    conn = db.connect()
    try:
        hits = scout_ideas.relevant(conn, args.task, limit=args.top)
        if getattr(args, "json", False):
            print(_json.dumps([{"kind": h["kind"], "idea": h["idea_text"], "gain": h.get("testable_gain"),
                                "status": h["status"]} for h in hits]))
            return 0
        if not hits:
            print("(no relevant scout ideas)")
        for h in hits:
            mark = "★integrated" if h["status"] == "integrated" else h["kind"]
            print(f"[{mark:11s}] {h['idea_text'][:70]}")
        return 0
    finally:
        conn.close()


def _cmd_dead_ends_sync(args: argparse.Namespace) -> int:
    """LAW 5 — populate dead-ends from abandoned (rebuild/pivot) episodes. Run on a cadence / once per
    session (NOT per prompt): it's a write, kept off the per-prompt recall hot path."""
    from ambient.store import db, deadends

    db.init()
    conn = db.connect()
    try:
        print(f"synced {deadends.from_episodes(conn)} new dead-end(s) from abandoned approaches")
    finally:
        conn.close()
    return 0


def _cmd_judgment_mine(args: argparse.Namespace) -> int:
    from ambient.judgment import mine
    argv = ["--once"] if args.once else ["--dry-run"]
    if args.projects:
        argv += ["--projects", args.projects]
    return mine.main(argv)


def _cmd_decisions(args: argparse.Namespace) -> int:
    from ambient.store import db, decisions

    db.init()
    conn = db.connect()
    try:
        if args.due:
            print(json.dumps({"due": decisions.due_for_review(conn)}, indent=2))
        else:
            print(json.dumps(decisions.summary(conn), indent=2))
    finally:
        conn.close()
    return 0


def _cmd_precompute(args: argparse.Namespace) -> int:
    from ambient.engine import precompute
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        data = precompute.precompute_day(conn)
        print(json.dumps({"precomputed": list(data.keys()),
                          "briefing_chars": len(data.get("briefing_narrative", ""))},
                         indent=2))
    finally:
        conn.close()
    return 0


def _cmd_export_training(args: argparse.Namespace) -> int:
    from ambient.config import paths
    from ambient.engine import learn
    from ambient.store import db

    db.init()
    conn = db.connect()
    out = args.out or str(paths().data_dir / "training.jsonl")
    try:
        n = learn.export_training(conn, out)
    finally:
        conn.close()
    print(json.dumps({"written": n, "path": out}))
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    from ambient import status as status_mod
    from ambient.store import db

    db.init()
    conn = db.connect()
    try:
        print(json.dumps(status_mod.collect(conn), indent=2))
    finally:
        conn.close()
    return 0


def _cmd_surface(args: argparse.Namespace) -> int:
    """Run only the surfacing API (foreground) — useful for testing the menubar."""
    import uvicorn

    from ambient.config import SURFACE_HOST, SURFACE_PORT
    from ambient.store import db

    db.init()
    uvicorn.run("ambient.surface.api:app", host=SURFACE_HOST, port=SURFACE_PORT,
                log_level="warning")
    return 0


def _cmd_tool_catalog(args: argparse.Namespace) -> int:
    """Regenerate the tool catalog the tool-scout reads before anything else runs.

    Two artifacts, for a measured reason: rendering all 567 installed tools costs ~31k tokens, which the
    scout would pay on EVERY prompt. So a small CORE (the working set) plus a greppable INDEX (the long
    tail — `ecc` alone ships 894 skills). See engine/tool_catalog.CORE_MAX_PER_PLUGIN.
    """
    from ambient.engine import tool_catalog as tc

    rows = tc.build(config_dir=args.config_dir)
    cat_path, idx_path = tc.default_path(), tc.index_path()

    if args.check:
        # Staleness check: compare the fingerprint on disk against the machine as it is NOW.
        want = tc.fingerprint(rows)
        have = None
        try:
            for line in cat_path.read_text(encoding="utf-8", errors="replace").splitlines()[:6]:
                m = re.search(r"fingerprint `([0-9a-f]+)`", line)
                if m:
                    have = m.group(1)
                    break
        except OSError:
            have = None
        fresh = have == want
        out = {"fresh": fresh, "on_disk": have, "machine": want, "tools": len(rows),
               "catalog": str(cat_path)}
        print(json.dumps(out, indent=2) if args.json else
              (f"catalog is FRESH ({want}, {len(rows)} tools)" if fresh else
               f"catalog is STALE — on disk {have or '(missing)'}, machine {want}. "
               f"Run `ambient tool-catalog` to refresh."))
        return 0 if fresh else 1

    if args.dry_run:
        c = tc.core(rows)
        print(f"would write {len(c)} core tools to {cat_path}")
        print(f"would write {len(rows)} indexed tools to {idx_path}")
        print("DRY RUN — nothing written")
        return 0

    core_rows = tc.core(rows)
    from ambient.store import queries as _q
    stamp = _q.utc_now().strftime("%Y-%m-%dT%H:%MZ")
    cat_path.parent.mkdir(parents=True, exist_ok=True)
    cat_path.write_text(tc.render(core_rows, generated_at=stamp,
                                machine_fp=tc.fingerprint(rows)), encoding="utf-8")
    idx_path.write_text(tc.render_index(rows), encoding="utf-8")

    if args.json:
        print(json.dumps({"core": len(core_rows), "indexed": len(rows),
                          "fingerprint": tc.fingerprint(rows),
                          "catalog": str(cat_path), "index": str(idx_path)}, indent=2))
    else:
        approx = len(tc.render(core_rows, generated_at=stamp,
                               machine_fp=tc.fingerprint(rows))) // 4
        print(f"core catalog  {len(core_rows):4} tools  (~{approx} tokens, read on every scout dispatch)")
        print(f"  -> {cat_path}")
        print(f"full index    {len(rows):4} tools  (greppable, read only when core misses)")
        print(f"  -> {idx_path}")
    return 0

def _cmd_scout_eval(args: argparse.Namespace) -> int:
    """The tool-scout scoreboard: what it recommended, what was TAKEN, and what it cost.

    Mines transcripts first so the numbers are current when you look — the alternative was asking the
    session to self-report each dispatch, which is the prompt-coach's failure mode (2,785 asks, 1-in-42
    compliance). The transcript cannot forget.
    """
    from ambient.engine import scout_mine
    from ambient.store import db as _db, tool_recommendations as tr

    conn = _db.connect()
    try:
        mined = {} if args.no_mine else scout_mine.mine(conn, limit=args.sessions)
        s = tr.summary(conn)
        if args.json:
            print(json.dumps({"mined": mined, **s}, indent=2))
            return 0

        if mined:
            print(f"mined {mined['sessions']} transcript(s): +{mined['recorded']} recommendation(s), "
                  f"{mined['graded']} graded\n")
        if not s["recommendations"]:
            print("no scout dispatches recorded yet.")
            print("The scout fires from deploy/route-hook.py; a session must be STARTED after the")
            print("tool-scout agent was installed for it to be dispatchable at all.")
            return 0

        nb = s["no_pick_rate"]
        print(f"scout dispatches: {s['dispatches']}   recommendations: {s['recommendations']}   "
              f"honest no-pick: {('%.0f%%' % (nb * 100)) if nb is not None else 'n/a'}")
        cost = s["scout_tokens_total"]
        print("scout cost: " + (f"~{cost:,} tokens total" if cost else
                                "not captured (subagent usage lives in the sidechain, not the parent "
                                "transcript) — this is unknown, NOT free") + "\n")
        print(f"{'tool':28} {'kind':8} {'rec':>4} {'used':>10}   demote?")
        for t in s["tools"]:
            if t["used_rate"] is None:
                rate = "not measured"
            elif t.get("not_taken_is_inferred"):
                rate = f"0/{t['graded']} not-seen"      # inferred absence, not an observed decline
            else:
                rate = f"{t['used']}/{t['graded']} ({t['used_rate']:.0%})"
            print(f"{t['tool'][:28]:28} {t['kind']:8} {t['recommended']:>4} {rate:>10}   "
                  f"{'DEMOTE' if t['demote'] else ''}")
        print(f"\n{s['note']}")
        if any(x.get("not_taken_is_inferred") for x in s["tools"]):
            print("`not-seen` = the tool never appeared later in the transcript. That is INFERRED "
                  "absence, not an observed decline —\nthe scout directive asks for a one-line reason "
                  "and none was given. Treat it as weak evidence, especially at small n.")
        if s["per_day"]:
            print("\nper day:")
            for d in s["per_day"][:7]:
                tok = f"~{d['tokens']:,} tokens" if d["tokens"] else "cost not captured"
                print(f"  {d['day']}  {d['dispatches']:>3} dispatch(es)  {tok}")
        demote = [t["tool"] for t in s["tools"] if t["demote"]]
        if demote:
            print(f"\nRecommended {tr.DEMOTE_AFTER_UNUSED}+ times and never taken — prune from the "
                  f"scout's core catalog: {', '.join(demote)}")
    finally:
        conn.close()
    return 0

def _cmd_hook_surface(args: argparse.Namespace) -> int:
    """What fires on every prompt and every tool call, and what it costs.

    Exists because a plugin's hook surface had to be measured BY HAND three times on 2026-07-29, and
    every time the answer was surprising: five hooks injecting ~800 competing tokens per prompt; a hook
    that fired ~619 times about a command that did not exist; a plugin registering 21 `node -e` hooks,
    four of them on every Bash call. A `/plugin install` is one command and its cost is invisible after.
    """
    from ambient.engine import hook_surface as hs

    r = hs.report(measure=args.measure, tool=args.tool)
    if args.json:
        print(json.dumps(r, indent=2))
        return 0

    print(f"{r['total']} registered hook(s) across {len(r['by_source'])} source(s)\n")
    print("by event")
    for ev, n in r["by_event"].items():
        print(f"  {ev:22} {n:3}")
    print("\nby source")
    for src, n in r["by_source"].items():
        print(f"  {src:38} {n:3}")

    print(f"\nFIRES ON ONE `{r['tool']}` CALL: {r['fires_per_tool_call']}"
          "   <- the number that costs latency")
    for row in hs.per_tool_call(r["rows"], r["tool"]):
        print(f"    [{row['event']}] matcher={row['matcher']:26} {row['source']}")
    print(f"\nON EVERY USER PROMPT: {r['on_user_prompt']}")
    for row in [x for x in r["rows"] if x["event"] == "UserPromptSubmit"]:
        print(f"    matcher={row['matcher']:8} {row['source']:34} {row['command'][:60]}")

    if args.measure:
        print("\nMEASURED (empty payload; a hook that mutates state is skipped, not run)")
        for m in sorted(r["measured"], key=lambda x: -(x.get("ms") or 0)):
            ms = "skipped" if m.get("ms") is None else f"{m['ms']:7.1f} ms"
            note = f"  ({m['skipped']})" if m.get("skipped") else ""
            print(f"    {ms:>10}  [{m['event']}] {m['source'][:30]}{note}")
        print(f"\n    total on one {r['tool']} call + one prompt: ~{r['measured_total_ms']:.0f} ms")
        print("    NOTE these run in PARALLEL per event, so wall time is nearer the max than the sum —")
        print("    but each is a real process spawn, and the sum is what the machine actually pays.")
    else:
        print("\n(pass --measure to time them — it RUNS each hook with an empty payload)")
    return 0

def _cmd_project_vocab(args: argparse.Namespace) -> int:
    """Mine the user's project nouns from his own repos — the lexicon a regex cannot contain.

    Two tiers, and the second exists because a one-tier filter fails: rejecting every dictionary word
    correctly blocks `budget`/`behavior`/`code` from firing on prose, but it ALSO blocks `dwell`,
    `backfill` and `cascade`, which are exactly the nouns this is for. So a common word that is also an
    identifier is WEAK — it counts only when a build verb is present.
    """
    import json as _j
    from ambient.engine import project_vocab as pv

    v = pv.build()
    path = pv.default_path()
    if args.check:
        have = pv.load(path)
        fresh = pv.fingerprint(have) == pv.fingerprint(v)
        print(_j.dumps({"fresh": fresh, "on_disk": pv.fingerprint(have),
                        "machine": pv.fingerprint(v)}, indent=2) if args.json else
              (f"vocabulary is FRESH ({pv.fingerprint(v)})" if fresh else
               "vocabulary is STALE — run `ambient project-vocab` to refresh"))
        return 0 if fresh else 1
    if args.dry_run:
        print(f"would write {len(v['strong'])} strong + {len(v['weak'])} weak terms to {path}")
        print("DRY RUN — nothing written")
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_j.dumps({"fingerprint": pv.fingerprint(v), **v}, indent=2))
    if args.json:
        print(_j.dumps({"strong": len(v["strong"]), "weak": len(v["weak"]),
                        "fingerprint": pv.fingerprint(v), "path": str(path)}, indent=2))
    else:
        print(f"strong {len(v['strong']):5}  (distinctive — counts as a code noun on its own)")
        print(f"weak   {len(v['weak']):5}  (ordinary English that is also an identifier — needs a build verb)")
        print(f"  -> {path}")
    return 0

def _cmd_route_label(args: argparse.Namespace) -> int:
    """Surface only the routing labels worth a human, and never change one on its own.

    Every label in this repo is Claude-authored, and Claude-authored labels have already been wrong two
    ways that cost real work: the same act labeled `heavy` in six places and `plain` in four across
    three files, and labels quietly bent to make a score look right. The user spot-checks rather than
    labeling wholesale, so this has to cost him minutes.
    """
    import glob as _glob
    from ambient.engine import route_labels as rl

    paths = args.files or sorted(_glob.glob(str(pathlib.Path(__file__).resolve().parent.parent
                                               / "tests" / "route_labels*.json")))
    classify = None
    if not args.no_classifier:
        try:
            import importlib.util as _il
            hook = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "route-hook.py"
            spec = _il.spec_from_file_location("route_hook", hook)
            mod = _il.module_from_spec(spec); spec.loader.exec_module(mod)
            feats, isdisc, _ = mod._classifier()
            classify = lambda t: mod.classify(t, str(pathlib.Path.cwd()), feats, isdisc)[0]  # noqa: E731
        except Exception:      # noqa: BLE001 — the classifier is one signal of three, not required
            classify = None

    if args.set is not None:
        ok = rl.apply(args.file, args.index, args.set, args.note)
        print(f"case {args.index} in {pathlib.Path(args.file).name} -> {args.set}" if ok
              else "no change written (bad route, bad index, or already that value)")
        return 0 if ok else 1

    r = rl.review(paths, classify=classify, limit=args.limit)
    if args.json:
        print(json.dumps(r, indent=2, default=str)); return 0

    print(f"{r['total_cases']} labeled cases across {len(paths)} file(s)")
    print(f"{r['needs_attention']} want a look "
          f"({r['counts']['inconsistent']} inconsistent, {r['counts']['lone']} lone, "
          f"{r['counts']['disputed']} disputed by the classifier)\n")

    if r["inconsistent"]:
        print("INCONSISTENT — near-identical prompts, different labels. One of each pair IS wrong.")
        for x in r["inconsistent"]:
            a, b = x["a"], x["b"]
            print(f"  ~{x['similarity']:.2f}")
            print(f"    [{a['route']:5}] {a['file']}#{a['index']}  {a['prompt'][:78]}")
            print(f"    [{b['route']:5}] {b['file']}#{b['index']}  {b['prompt'][:78]}")
        print()
    if r["lone"]:
        print("LONE — every near neighbour carries a different label.")
        for x in r["lone"]:
            c = x["case"]
            print(f"    [{c['route']:5}] {c['file']}#{c['index']}  {c['prompt'][:78]}")
            for n in x["neighbours"][:2]:
                print(f"        vs [{n['route']:5}] ~{n['similarity']:.2f}  {n['prompt'][:66]}")
        print()
    if r["disputed"]:
        print(f"DISPUTED — the classifier disagrees (showing {len(r['disputed'])}). Usually the")
        print("classifier is wrong; when it is not, the label teaches the wrong thing forever.")
        for x in r["disputed"][:12]:
            c = x["case"]
            print(f"    label {c['route']:5} vs classifier {x['classifier']:5}  "
                  f"{c['file']}#{c['index']}  {c['prompt'][:62]}")
        print()
    print("To change one:  ambient route-label --file <path> --index <n> --set <route> [--note ...]")
    print("One at a time, on purpose — a tool that can bulk-rewrite labels can quietly move the benchmark.")
    return 0

def _cmd_route_eval(args: argparse.Namespace) -> int:
    """The prompt router's scoreboard (deploy/route-hook.py): per-route counts, mean tokens injected, and
    compliance WHERE KNOWN — never a fabricated 0% for the not-yet-measured case.

    Mines transcripts first (like scout-eval), because `complied` had a column and a writer function and
    NOTHING that called it — 128 rows, all NULL. engine/route_mine judges each directive from the raw
    JSONL rather than asking the session, and the mine is idempotent, so doing it when someone looks at
    the numbers keeps them current for free.

    Two service flags exist for the hook's DEGRADED path (a bare `python3` can't import this package):
    --recall returns dead-ends AND scout hits in ONE process so the router never pays two process starts,
    and --record writes a decision row. Both are inert when the hook runs under the brain venv, which does
    the same work in-process. NEITHER mines — a hook must never pay for a report.
    """
    import json as _json

    from ambient.store import db, route_decisions

    if args.recall is not None:
        from ambient.store import deadends, scout_ideas
        db.init()
        conn = db.connect()
        try:
            de = [{"approach": h["approach"], "why": h["why_failed"], "fundamental": bool(h["fundamental"])}
                  for h in deadends.relevant(conn, args.recall, limit=3, semantic=False)]
            sc = [{"kind": h["kind"], "idea": h["idea_text"], "status": h["status"]}
                  for h in scout_ideas.relevant(conn, args.recall, limit=2)]
            print(_json.dumps({"dead_ends": de, "scouts": sc}))
        finally:
            conn.close()
        return 0

    db.init()
    conn = db.connect()
    try:
        if args.record is not None:
            route_decisions.record(conn, _json.loads(args.record))
            return 0
        mined = {}
        if not getattr(args, "no_mine", False):
            from ambient.engine import route_mine
            mined = route_mine.mine(conn, limit=args.sessions)
        s = route_decisions.summary(conn)
        if args.json:
            print(_json.dumps({"mined": mined, **s}))
            return 0
        if not s["total"]:
            print("(no routing decisions recorded yet)")
            return 0
        if mined:
            print(f"mined {mined['sessions']} transcript(s): {mined['complied']} compliance verdict(s) "
                  f"newly written, {mined['scout']} scout verdict(s)")
            if mined["no_transcript"]:
                print(f"  {mined['no_transcript']} session id(s) covering {mined['no_transcript_rows']} "
                      f"row(s) have NO transcript on disk (test fixtures / audit scripts wrote them to "
                      f"the real DB) — those rows can NEVER be judged, and that is why the measured\n"
                      f"  denominator is far below the row count. They are unmeasurABLE, not unmeasured.")
            print()
        print(f"routing decisions: {s['total']}   mean tokens injected: {s['mean_tokens']}   "
              f"(baseline before the router: ~800)")
        print(f"{'route':8s} {'n':>6s} {'mean tok':>9s} {'compliance':>16s}")
        for r in s["routes"]:
            if not r["applicable"]:
                comp = "n/a (no ask)"          # NOT 0% — nothing was asked of these prompts
            elif r["compliance"] is None:
                comp = "not measured"
            else:
                comp = f"{r['compliance']:.0%} of {r['graded']}"
            print(f"{r['route']:8s} {r['n']:6d} {r['mean_tokens']:9.1f} {comp:>16s}")
        sc = s["scout"]
        if sc["emitted"]:
            rate = ("not measured" if sc["rate"] is None
                    else f"{sc['rate']:.0%} ({sc['dispatched']}/{sc['graded']})")
            print(f"\ntool-scout directive: emitted on {sc['emitted']} decision(s), dispatched {rate}")
            print("  (whether the scout RAN — separate from `scout-eval`, which scores whether its picks "
                  "were taken)")
        blocks = s.get("blocks") or {}
        if blocks:
            print("\nblocks actually emitted")
            for name, n in blocks.items():
                print(f"  {name:12s} {n:5d}")
        elif s.get("total"):
            print("\nblocks actually emitted: none recorded yet "
                  "(rows written before the `blocks` column existed do not have it)")
        print(f"\ncompliance: {s['compliance_note']}; "
              f"{s['decisions_with_drops']} decision(s) hit the 250-token cap")
        print(s["not_applicable_note"])
    finally:
        conn.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ambient")
    p.add_argument("--version", action="version", version=f"ambient {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    brain = sub.add_parser("brain", help="run / initialise the brain")
    brain.add_argument("--init", action="store_true", help="initialise the store and exit")
    brain.add_argument("--interval", type=float, default=1.0,
                       help="spool poll interval in seconds (default 1.0)")
    brain.add_argument("--poll-interval", type=float, default=300.0,
                       help="calendar poll interval in seconds (default 300)")
    brain.set_defaults(func=_cmd_brain)

    ingest = sub.add_parser("ingest-file", help="dev: ingest an NDJSON file")
    ingest.add_argument("path")
    ingest.set_defaults(func=_cmd_ingest_file)

    mcp_p = sub.add_parser("mcp", help="run the MCP server (stdio, or --http remote)")
    mcp_p.add_argument("--http", action="store_true",
                       help="serve over Streamable HTTP (remote connector)")
    mcp_p.add_argument("--host", default="127.0.0.1")
    mcp_p.add_argument("--port", type=int, default=8766)
    mcp_p.add_argument("--issuer", help="public OAuth issuer URL (the Funnel URL)")
    mcp_p.set_defaults(func=_cmd_mcp)

    resolve_p = sub.add_parser("resolve", help="seed entities + resolve events")
    resolve_p.add_argument("--llm", action="store_true",
                           help="use the local LLM to propose new entities")
    resolve_p.set_defaults(func=_cmd_resolve)

    surface_p = sub.add_parser("surface", help="run only the surfacing API")
    surface_p.set_defaults(func=_cmd_surface)

    status_p = sub.add_parser("status", help="show capture/connector/model status")
    status_p.set_defaults(func=_cmd_status)

    bloom_p = sub.add_parser("bloom-size", help="size the flower's bloom for an intent (none|bud|full)")
    bloom_p.add_argument("text", help="the incoming intent")
    bloom_p.add_argument("--json", action="store_true", help="emit {size, why, score} as JSON")
    bloom_p.set_defaults(func=_cmd_bloom_size)

    authtok_p = sub.add_parser("authority-token",
                               help="establish / reveal / rotate the privileged authority token")
    authtok_p.add_argument("--show", action="store_true", help="print the token value")
    authtok_p.add_argument("--rotate", action="store_true", help="replace with a fresh token (invalidates the old)")
    authtok_p.set_defaults(func=_cmd_authority_token)

    learn_p = sub.add_parser("learn", help="catch precision + adaptive tuning")
    learn_p.add_argument("--retune", action="store_true",
                         help="expire stale catches + recompute tuning now")
    learn_p.set_defaults(func=_cmd_learn)

    precompute_p = sub.add_parser(
        "precompute", help="nightly: big-model briefing narrative → cache (AC power)")
    precompute_p.set_defaults(func=_cmd_precompute)

    distill_p = sub.add_parser(
        "distill-status", help="teacher corpus size + twin eval/promotion status")
    distill_p.set_defaults(func=_cmd_distill_status)

    decisions_p = sub.add_parser(
        "decisions", help="deal-judgment calibration scorecard (--due for review queue)")
    decisions_p.add_argument("--due", action="store_true",
                             help="show decisions due for an outcome review")
    decisions_p.set_defaults(func=_cmd_decisions)

    twineval_p = sub.add_parser(
        "twin-eval", help="benchmark the twin vs the big model; store win-rate")
    twineval_p.set_defaults(func=_cmd_twin_eval)

    reward_p = sub.add_parser(
        "drive-reward",
        help="train/eval the style reward model (reorders /style-review only; never promotes)")
    reward_p.add_argument("--eval-only", action="store_true",
                          help="show the stored eval + label summary without retraining")
    reward_p.set_defaults(func=_cmd_drive_reward)

    ot_p = sub.add_parser(
        "outcome-train", help="train the dense outcome model on code_prompts (what lands cleanly)")
    ot_p.set_defaults(func=_cmd_outcome_train)

    et_p = sub.add_parser(
        "endorse-train", help="train the endorsement reward from revealed behavior (what the user approves)")
    et_p.set_defaults(func=_cmd_endorse_train)

    dx_p = sub.add_parser(
        "drive-extract", help="qwen upkeep: extract next-drive episodes from new transcripts")
    dx_p.add_argument("--files", type=int, default=60, help="max transcript files this pass")
    dx_p.add_argument("--no-enrich", action="store_true", help="deterministic class only (skip qwen)")
    dx_p.add_argument("--sample", type=int, default=0, help="instead of extracting, print N episodes to eyeball")
    dx_p.set_defaults(func=_cmd_drive_extract)

    de_p = sub.add_parser(
        "drive-eval", help="offline proof: does kNN-retrieval predict the user's next drive above the floor?")
    de_p.add_argument("--k", type=int, default=8, help="neighbors for the retrieval vote")
    de_p.set_defaults(func=_cmd_drive_eval)

    re_p = sub.add_parser(
        "redline-eval", help="live gate self-measurement: precision/recall of ⚠ flags vs interventions")
    re_p.set_defaults(func=_cmd_redline_eval)

    std_p = sub.add_parser(
        "standard", help="print the user's Standard (floor: redline + ceiling: go-bigger) for any tool to verify against"
    )
    std_p.add_argument("--check", metavar="DIFF", help="evaluate the DETERMINISTIC objective-floor checks "
                       "against a unified diff (file path, or '-' for stdin) — machine-anchored auto-fails")
    std_p.set_defaults(func=_cmd_standard)

    so_p = sub.add_parser(
        "seal-oracle", help="Pillar 5: SEAL a ground-truth oracle for a capability (the human act the promote "
                            "gate is useless without)")
    so_p.add_argument("--capability", required=True, help="the capability this oracle judges (e.g. auto_triage)")
    so_p.add_argument("--oracle-file", required=True, help="path to the oracle (a test file / checker) to pin")
    so_p.add_argument("--author", default=None,
                      help="WHO authored the oracle — must differ from any candidate it judges (default: you)")
    so_p.add_argument("--repo", default=None,
                      help="store the oracle_ref relative to this repo root (portable across worktrees)")
    so_p.add_argument("--notes", default=None, help="why this is the bar")
    so_p.set_defaults(func=_cmd_seal_oracle)

    fr_p = sub.add_parser(
        "flower-ready", help="which flower work-items are one `bin/flower-merge` away — and which are blocked "
                             "on a missing sealed oracle (prints the exact command for each)")
    fr_p.add_argument("--repo", default=None, help="repo the printed commands should target (default: cwd)")
    fr_p.add_argument("--run", default=None, help="narrow to one run_id (default: every run)")
    fr_p.add_argument("--json", action="store_true", help="emit the buckets as JSON (for hooks)")
    fr_p.set_defaults(func=_cmd_flower_ready)

    ft_p = sub.add_parser(
        "flower-triage", help="mark abandoned pending work-items dead (DRY RUN unless --apply)")
    ft_p.add_argument("--older-than-days", type=int, default=7,
                      help="how long a pending item must have sat untouched to count as abandoned (default 7)")
    ft_p.add_argument("--run", default=None, help="narrow to one run_id (default: every run)")
    ft_p.add_argument("--apply", action="store_true",
                      help="actually write the `dead` status — without this NOTHING is written")
    ft_p.add_argument("--json", action="store_true", help="emit the result as JSON")
    ft_p.set_defaults(func=_cmd_flower_triage)

    fs_p = sub.add_parser(
        "friction-scan", help="mine transcripts for repeated automatable frictions (ranked); notice+ask")
    fs_p.add_argument("--files", type=int, default=150, help="max transcript files to scan")
    fs_p.add_argument("--top", type=int, default=20, help="top-N candidates")
    fs_p.set_defaults(func=_cmd_friction_scan)

    vs_p = sub.add_parser(
        "violations-scan", help="LAW 6: surface principles the redline gate keeps failing to prevent (ranked)")
    vs_p.add_argument("--min-count", type=int, default=3, help="min recurrences to surface a candidate")
    vs_p.add_argument("--top", type=int, default=20, help="top-N candidates")
    vs_p.add_argument("--json", action="store_true", help="emit open candidates as JSON (for the surface hook)")
    vs_p.set_defaults(func=_cmd_violations_scan)

    de_p = sub.add_parser(
        "dead-ends", help="LAW 5: approaches already tried for a task and WHY they failed (don't repeat them)")
    de_p.add_argument("task", help="the current task / what you're about to attempt")
    de_p.add_argument("--top", type=int, default=8, help="top-N relevant dead-ends")
    de_p.add_argument("--json", action="store_true", help="emit JSON (for the auto-inject hook)")
    de_p.add_argument("--fast", action="store_true",
                      help="hook path: token-only recall, no Ollama embed, no populate (never taxes a prompt)")
    de_p.set_defaults(func=_cmd_dead_ends)

    sub.add_parser("dead-ends-sync",
                   help="LAW 5: populate dead-ends from abandoned episodes (cadence/session, not per-prompt)"
                   ).set_defaults(func=_cmd_dead_ends_sync)

    sr_p = sub.add_parser(
        "scout-recall", help="generative scouts: ideas (what-if/alt-path/add-on) relevant to the current task")
    sr_p.add_argument("task", help="the current task / what you're building")
    sr_p.add_argument("--top", type=int, default=5, help="top-N relevant scout ideas")
    sr_p.add_argument("--json", action="store_true", help="emit JSON (for the auto-inject hook)")
    sr_p.set_defaults(func=_cmd_scout_recall)

    sub.add_parser("sharpen",
                   help="Pillar 4: a deliberate-practice rep from your decision history (trains taste)"
                   ).set_defaults(func=_cmd_sharpen)
    sa_p = sub.add_parser("sharpen-answer", help="Pillar 4: answer a rep (reveal + score the prediction)")
    sa_p.add_argument("rep_id", type=int)
    sa_p.add_argument("prediction", help="your predicted verdict (A/B, or redline/rebuild/pivot/correct/accept)")
    sa_p.add_argument("--why", default=None, help="your reasoning (the rep that forges taste)")
    sa_p.set_defaults(func=_cmd_sharpen_answer)

    rde_p = sub.add_parser("record-dead-end", help="LAW 5: record a failed approach (for cub/keel to feed)")
    rde_p.add_argument("--task", required=True, help="what was being attempted")
    rde_p.add_argument("--approach", required=True, help="the approach that failed")
    rde_p.add_argument("--why", required=True, help="WHY it failed (required — a reasonless dead-end is noise)")
    rde_p.add_argument("--fundamental", action="store_true", help="don't retry this shape at all")
    rde_p.add_argument("--source", default="tool", help="keel | cub | tool | manual")
    rde_p.set_defaults(func=_cmd_record_dead_end)

    jm_p = sub.add_parser(
        "judgment-mine", help="mine judgment candidates (corrections/rebuilds/taste) from transcripts")
    jm_p.add_argument("--once", action="store_true", help="insert candidates (default: dry-run)")
    jm_p.add_argument("--projects", default=None)
    jm_p.set_defaults(func=_cmd_judgment_mine)

    export_p = sub.add_parser("export-training",
                              help="write the JSONL training corpus (fine-tune seam)")
    export_p.add_argument("--out", help="output path (default <dataDir>/training.jsonl)")
    export_p.set_defaults(func=_cmd_export_training)

    wipe_p = sub.add_parser("wipe", help="erase all captured data (panic)")
    wipe_p.add_argument("--all", action="store_true",
                        help="also remove settings + the spool key")
    wipe_p.set_defaults(func=_cmd_wipe)

    audit_p = sub.add_parser("audit", help="show the MCP access ledger")
    audit_p.add_argument("--limit", type=int, default=50)
    audit_p.set_defaults(func=_cmd_audit)

    sync_p = sub.add_parser("sync", help="push the curated feed to the dashboard")
    sync_p.add_argument("--enable", action="store_true")
    sync_p.add_argument("--disable", action="store_true")
    sync_p.add_argument("--now", action="store_true", help="push once now")
    sync_p.add_argument("--url", help="dashboard base URL")
    sync_p.add_argument("--token", help="ingest bearer token (stored in Keychain)")
    sync_p.set_defaults(func=_cmd_sync)

    config_p = sub.add_parser("config", help="view/edit privacy config")
    config_p.add_argument("--pause", action="store_true", help="stop all capture")
    config_p.add_argument("--resume", action="store_true", help="resume capture")
    config_p.add_argument("--deny", metavar="BUNDLE_ID", help="add app to denylist")
    config_p.add_argument("--allow", metavar="BUNDLE_ID", help="remove app from denylist")
    config_p.add_argument("--redaction", action="store_true", help="enable redaction")
    config_p.add_argument("--no-redaction", dest="no_redaction", action="store_true",
                          help="disable redaction")
    config_p.add_argument("--autonomy-on", dest="autonomy_on", action="store_true",
                          help="enable the autonomy ladder (internal actions only)")
    config_p.add_argument("--autonomy-off", dest="autonomy_off", action="store_true",
                          help="disable the autonomy ladder")
    config_p.add_argument("--autonomy-ceiling", dest="autonomy_ceiling", type=int,
                          metavar="N", help="max autonomy rung the user allows (0-3; 0=propose-only)")
    config_p.add_argument("--relationships-on", dest="relationships_on", action="store_true",
                          help="enable the people relationship radar (propose-only)")
    config_p.add_argument("--relationships-off", dest="relationships_off", action="store_true",
                          help="disable the people relationship radar")
    config_p.add_argument("--comms-on", dest="comms_on", action="store_true",
                          help="enable the owed-reply radar (reads iMessage/email metadata)")
    config_p.add_argument("--comms-off", dest="comms_off", action="store_true",
                          help="disable the owed-reply radar (stops reading message metadata)")
    config_p.add_argument("--hermes-on", dest="hermes_on", action="store_true",
                          help="enable Hermes dispatch (route actionable catches to kanban)")
    config_p.add_argument("--hermes-off", dest="hermes_off", action="store_true",
                          help="disable Hermes dispatch")
    config_p.add_argument("--hermes-interval", dest="hermes_interval", type=int,
                          help="seconds between Hermes dispatch sweeps (min 10)")
    config_p.set_defaults(func=_cmd_config)

    hermes_p = sub.add_parser("hermes-dispatch", help="manually dispatch pending catches to Hermes kanban")
    hermes_p.add_argument("--dry-run", action="store_true",
                          help="show what would be dispatched without creating tasks")
    hermes_p.set_defaults(func=_cmd_hermes_dispatch)

    autonomy_p = sub.add_parser(
        "autonomy", help="show the twin's earned rung + recent auto-actions; --undo to reverse")
    autonomy_p.add_argument("--undo", type=int, metavar="LOG_ID",
                            help="reverse a logged autonomous action")
    autonomy_p.set_defaults(func=_cmd_autonomy)

    secure_p = sub.add_parser("secure", help="encrypt the DB at rest (SQLCipher)")
    g = secure_p.add_mutually_exclusive_group()
    g.add_argument("--encrypt", action="store_true", help="encrypt the plaintext DB")
    g.add_argument("--decrypt", action="store_true", help="decrypt back to plaintext")
    g.add_argument("--status", action="store_true", help="report encryption status")
    secure_p.set_defaults(func=_cmd_secure)

    tc_p = sub.add_parser(
        "tool-catalog", help="regenerate the tool catalog the tool-scout reads (core + greppable index)")
    tc_p.add_argument("--check", action="store_true",
                      help="report whether the catalog on disk matches this machine; exit 1 if stale")
    tc_p.add_argument("--dry-run", action="store_true", help="show what would be written, write nothing")
    tc_p.add_argument("--config-dir", default=None,
                      help="Claude config dir to walk (default ~/.claude); for tests and fixtures")
    tc_p.add_argument("--json", action="store_true", help="machine-readable output")
    tc_p.set_defaults(func=_cmd_tool_catalog)

    se_p = sub.add_parser(
        "scout-eval", help="tool-scout scoreboard: recommended vs USED, honest no-pick rate, and cost")
    se_p.add_argument("--json", action="store_true", help="machine-readable output")
    se_p.add_argument("--sessions", type=int, default=60, help="how many recent transcripts to mine")
    se_p.add_argument("--no-mine", action="store_true", help="report only; do not mine transcripts first")
    se_p.set_defaults(func=_cmd_scout_eval)

    hsp = sub.add_parser(
        "hook-surface", help="what fires on every prompt and tool call, from every source, and its cost")
    hsp.add_argument("--measure", action="store_true",
                     help="time each hook by RUNNING it with an empty payload (skips mutating ones)")
    hsp.add_argument("--tool", default="Bash", help="which tool's call to expand matchers against")
    hsp.add_argument("--json", action="store_true", help="machine-readable output")
    hsp.set_defaults(func=_cmd_hook_surface)

    pv_p = sub.add_parser(
        "project-vocab", help="mine project nouns from your repos so the router can recognise them")
    pv_p.add_argument("--check", action="store_true", help="report staleness; exit 1 if stale")
    pv_p.add_argument("--dry-run", action="store_true", help="show what would be written, write nothing")
    pv_p.add_argument("--json", action="store_true", help="machine-readable output")
    pv_p.set_defaults(func=_cmd_project_vocab)

    rl_p = sub.add_parser(
        "route-label", help="surface only the routing labels worth a human; change one explicitly")
    rl_p.add_argument("files", nargs="*", help="label files (default: all tests/route_labels*.json)")
    rl_p.add_argument("--limit", type=int, default=25, help="max rows per section")
    rl_p.add_argument("--no-classifier", action="store_true", help="skip the disputed-by-classifier pass")
    rl_p.add_argument("--file", help="with --set: which label file to edit")
    rl_p.add_argument("--index", type=int, help="with --set: which case")
    rl_p.add_argument("--set", choices=("none", "plain", "heavy"), help="write ONE label")
    rl_p.add_argument("--note", help="why, recorded in the file so a change is never silent")
    rl_p.add_argument("--json", action="store_true", help="machine-readable output")
    rl_p.set_defaults(func=_cmd_route_label)

    re_p = sub.add_parser(
        "route-eval", help="prompt-router scoreboard: per-route counts, mean tokens injected, compliance")
    re_p.add_argument("--json", action="store_true", help="emit the summary as JSON")
    re_p.add_argument("--recall", metavar="TASK", default=None,
                      help="hook service path: dead-ends + scout hits for TASK in one process (JSON)")
    re_p.add_argument("--record", metavar="JSON", default=None,
                      help="hook service path: record one decision row (JSON; prompt_sha only, never text)")
    re_p.add_argument("--sessions", type=int, default=60, help="how many recent transcripts to mine")
    re_p.add_argument("--no-mine", action="store_true", help="report only; do not mine transcripts first")
    re_p.set_defaults(func=_cmd_route_eval)

    auth_p = sub.add_parser("auth", help="connect a calendar (read-only OAuth)")
    auth_p.add_argument("provider", choices=["ms", "google"])
    auth_p.add_argument("--client-id", help="Azure app (client) id [ms]")
    auth_p.add_argument("--tenant", help="Azure directory (tenant) id [ms]")
    auth_p.set_defaults(func=_cmd_auth)

    poll_p = sub.add_parser("poll", help="one-shot poll of configured calendars")
    poll_p.set_defaults(func=_cmd_poll)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
