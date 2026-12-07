"""isa — the Insta-Save CLI: argument parsing and dispatch to the stages."""

import argparse
import dataclasses
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from dotenv import dotenv_values
from notion_client import Client
from notion_client.errors import NotionClientErrorBase

from insta_save.config.env import load_env as _load_env
from insta_save.config.renamed import refuse_renamed_config
from insta_save.config.run import load_run_config as _load_run
from insta_save.config.collections import load_collections as _load_collections
from insta_save.config.tags import load_vocab, load_vocab_or_empty
from insta_save.adapters.notion import ensure_schema
from insta_save.helpers import tui
from insta_save.helpers.prompts import load_prompt
from insta_save.helpers.observability import StageProgress, setup_logging
from insta_save.stages.extract import run_extract_stage
from insta_save.stages import enrich
from insta_save.orchestrator.calibrate_gate import run_calibrate_gate
from insta_save.helpers.backup import backup, restore_check
from insta_save.backends.base import get_backend, TerminalBackendError
from insta_save.routing.config import load_routes
from insta_save.orchestrator import guardrails
from insta_save.orchestrator.preflight import preflight
from insta_save.orchestrator.status_report import (
    build_status,
    retag_group as _retag_group,
    retry_failed as _retry_failed,
)
from insta_save.orchestrator.config_gate import ensure_run_json, run_config_gate
from insta_save.setup.files import copy_examples, fill_env_values
from insta_save.setup.help import ensure_help, help_missing
from insta_save.setup.workspace import (
    ARCHIVE_SECTION,
    apply_workspace,
    parse_page_id,
    plan_workspace,
)

STAGES = ["discover", "ingest", "select", "extract", "calibrate", "enrich", "deterministic",
          "route", "knowledge", "meals", "research"]


def _guard(load, *args, **kwargs):
    """Call a config loader, converting its known errors into a clean, actionable SystemExit
    instead of a raw traceback. Used on the secondary commands / --stage handlers (the
    `isa run` path has its own targeted handling)."""
    try:
        return load(*args, **kwargs)
    except (RuntimeError, FileNotFoundError, ValueError, KeyError, json.JSONDecodeError) as exc:
        raise SystemExit(str(exc))


def _rel(p: str) -> str:
    """Return a relative form of an absolute log path for readable console output."""
    return os.path.relpath(str(p))

_STATUS_COLS = ("Imported", "Queued", "Extracted", "Tagged", "Routed", "Distributed", "Misrouted",
                "Failed", "remaining")


def _print_status_table(rows: list[dict]) -> None:
    """Render per-group pipeline counts using rich.Table."""
    from rich.table import Table
    from rich.console import Console

    table = Table(title="Pipeline status", show_header=True, header_style="bold")
    table.add_column("Group", style="cyan", no_wrap=True)
    for col in _STATUS_COLS:
        table.add_column(col, justify="right")

    for row in rows:
        is_total = row["group"] == "TOTAL"
        style = "bold" if is_total else None
        table.add_row(
            row["group"],
            *[str(row.get(c, 0)) for c in _STATUS_COLS],
            style=style,
        )

    Console().print(table)


# The checkout `load_env` reads `.env` from; config/ and the README sit beside it.
_REPO_ROOT = Path(__file__).resolve().parent.parent

_SETUP_ENV_FIELDS = {
    "NOTION_DATABASE_ID": "notion_database_id",
    "NOTION_KNOWLEDGE_DATABASE_ID": "notion_knowledge_database_id",
    "NOTION_RECIPE_DATABASE_ID": "notion_recipe_database_id",
    "NOTION_GROCERY_DATABASE_ID": "notion_grocery_database_id",
    "NOTION_RESEARCH_DATABASE_ID": "notion_intel_database_id",
}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="isa", description="Insta-Save v2 pipeline.")
    sub = p.add_subparsers(dest="command", required=True)

    disc = sub.add_parser("discover", help="Surface collections + configure / diff + crawl grids.")
    disc.add_argument("--headed", action="store_true")
    disc.add_argument("--fresh", action="store_true", help="Ignore reusable snapshots.")
    disc.add_argument("--collection", default=None, help="Limit crawl to one collection.")
    disc.add_argument("--ig-username", default=None, help="Override IG_USERNAME from env.")

    run = sub.add_parser("run", help="Run the pipeline (a mode, or a single stage).")
    run.add_argument("--mode", choices=["first-time", "incremental"], default="incremental")
    run.add_argument("--stage", choices=STAGES, default=None)
    run.add_argument("--group", default=None)
    run.add_argument("--build-key", action="store_true",
                     help="route: build the frozen answer key from live Notion (read-only)")
    run.add_argument("--evaluate", action="store_true",
                     help="route: score boundary routing against tag routing on the answer key")
    run.add_argument("--source-id", default=None,
                     help="route: route this one item (e.g. a collection-less item); "
                          "research: limit to these source ids, comma-separated")
    run.add_argument("--limit", type=int, default=None)
    run.add_argument("--reextract", action="store_true")
    run.add_argument("--retry-failed", action="store_true")
    run.add_argument("--retag", action="store_true")
    run.add_argument("--prepare", action="store_true")
    run.add_argument("--apply", action="store_true")
    run.add_argument("--collection", default=None)
    run.add_argument("--fresh", action="store_true")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--headed", action="store_true")
    run.add_argument("--confirm-removed", action="append", default=None)
    run.add_argument("--lane", choices=["text", "vision"], default=None,
                     help="enrich: limit to one lane (default: drain text, then vision)")
    run.add_argument("--status", action="store_true")
    run.add_argument("--select-mode", choices=["inline", "editor"], default="inline")
    run.add_argument("--target", default=None,
                     help="knowledge: the route_target page name to ingest into")
    run.add_argument("--rebuild", action="store_true",
                     help="knowledge: remove ISA's entries from --target, keep your text, "
                          "reset its items to Routed")
    run.add_argument("--tables", action="store_true",
                     help="knowledge: run only the table pass on --target (no new items)")
    run.add_argument("--boundary-check", action="store_true",
                     help="route: let each page's Boundary check the tags' page (a --dry-run asks "
                          "the model and saves its moves; the live run replays them)")
    run.add_argument("--reroute", action="store_true",
                     help="route: re-evaluate already-Routed items against the current routes.json")
    run.add_argument("--add-columns", action="store_true",
                     help="knowledge, meals, research: add the columns and options the stage "
                          "writes to your Notion databases")
    run.add_argument("--accept-possible", default=None,
                     help="research --apply: comma-separated source ids whose possible match (a "
                          "name, handle or shop-domain key match to one of your rows) is accepted")
    run.add_argument("--yes", action="store_true",
                     help="skip the confirmation for knowledge, meals and research --apply, "
                          "knowledge --rebuild, and knowledge, meals and research --add-columns")

    st = sub.add_parser("status", help="Per-group counts: imported/extracted/tagged/failed/left.")
    st.add_argument("--retry-failed", action="store_true",
                    help="Requeue all Failed items back to their inferred prior status.")
    bk = sub.add_parser("backup", help="Snapshot Notion to JSON.")
    bk.add_argument("--restore-check", action="store_true")
    su = sub.add_parser("setup", help="Build the Notion workspace under one page you connected.")
    su.add_argument("--page", default=None, help="Link or id of the Notion page to build under.")
    su.add_argument(
        "--with",
        dest="with_names",
        default=None,
        help="Destinations to set up too: knowledge, meals, research, or all "
        "(comma-separated). Without it, only the archive.",
    )
    su.add_argument("--yes", action="store_true", help="Skip the confirmation.")
    return p


def _dispatch_retag(args) -> None:
    if args.stage != "enrich":
        raise SystemExit("isa run --retag: only with --stage enrich")
    if not args.group:
        raise SystemExit("isa run --stage enrich --retag: --group is required")
    env = _guard(_load_env)
    collections_cfg = _guard(_load_collections)
    print(f"Logging to {_rel(setup_logging('retag'))}")
    r = _retag_group(env, collections_cfg, args.group, dry_run=args.dry_run)
    by_status = r["by_status"]
    selected = (
        f"Retag {args.group}: selected {r['selected']} "
        f"(Tagged {by_status['Tagged']}, Routed {by_status['Routed']})"
    )
    if args.dry_run:
        print(f"{selected} — dry run, nothing written")
        return
    failed = f" · failed {r['failed']} (see the log)" if r["failed"] else ""
    print(
        f"{selected} · requeued {r['requeued']} · "
        f"skipped {r['skipped_status_changed']} (status changed){failed}"
    )
    if r["failed"]:
        print(
            f"  To retry the failed items: re-run isa run --stage enrich --group {args.group} --retag"
        )
    if r["requeued"]:
        print(
            f"  Next: isa run --stage enrich --group {args.group}, "
            f"then isa run --stage route --group {args.group}"
        )


def dispatch_run(args) -> None:
    if args.retag:
        _dispatch_retag(args)
        return
    if args.stage == "extract":
        env = _guard(_load_env)
        run_cfg = _guard(_load_run)
        collections_cfg = _guard(_load_collections)
        ensure_schema(env)
        log_path = setup_logging("extract")
        print(f"Logging to {_rel(log_path)}")
        with StageProgress("Extract") as progress:
            run_extract_stage(
                env, run_cfg.extract, progress,
                limit=args.limit, group=args.group,
                collections_cfg=collections_cfg, reextract=args.reextract)
        return
    if args.stage == "calibrate":
        # Standalone interactive vocab editor (same gate the first-time loop runs inline):
        # sample -> backend drafts -> you reject/add + preview -> lock into config/tags.json.
        if not args.group:
            raise SystemExit("isa run --stage calibrate: --group is required")
        env = _guard(_load_env)
        run_cfg = _guard(_load_run)
        collections_cfg = _guard(_load_collections)
        backend = get_backend(run_cfg.enrich.backend)
        print(f"Logging to {_rel(setup_logging('calibrate'))}")
        run_calibrate_gate(env, run_cfg, collections_cfg=collections_cfg,
                           backend=backend, group=args.group)
        return

    if args.stage == "enrich":
        from insta_save.backends import base
        # validate args BEFORE loading config/vocab (fail fast; agent-filled --apply reads
        # the group from batch.json, so it needs no --group). load_vocab() must not run for a
        # bad-args prepare — config/tags.json may not exist until calibrate has locked it.
        env = _guard(_load_env)
        run_cfg = _guard(_load_run)
        # enrich writes primary_topic, so it needs the same schema guarantee as every other
        # write stage — without it a DB predating the property fails the whole page update.
        ensure_schema(env)
        backend = base.get_backend(run_cfg.enrich.backend)
        budgets = backend.batch_budgets(run_cfg)

        # Vision preflight: a backend that can't see images must never run the vision lane.
        if args.lane == "vision" and not backend.VISION_CAPABLE:
            raise SystemExit(f"enrich backend {backend.NAME!r} is not vision-capable; "
                             "the vision lane requires a vision-capable backend")

        # --status: backend-agnostic remaining-enrichable count (a Notion query via cowork).
        if args.status:
            if not args.group:
                raise SystemExit("isa run --stage enrich --status: --group is required")
            from insta_save.backends import cowork
            collections_cfg = _guard(_load_collections)
            print(f"{args.group}: {cowork.status(env, collections_cfg, args.group)} "
                  f"enrichable remaining")
            return

        statuses = ["Extracted"]
        lane = args.lane or "text"  # the agent-filled prepare path runs one lane per call
        if lane == "vision":
            kinds = {"Carousel", "Post"}
            template = load_prompt("enrich_vision_v2.1.txt")
            image_budget = budgets.image_token_budget
        else:
            kinds = {"Reel", "IGTV"}
            template = load_prompt("enrich_v2.1.txt")
            image_budget = None

        if backend.AUTOMATED:
            # local/api fill results.json in-process, so one invocation DRAINS the group:
            # drain_enrich_group loops prepare→fill→apply per lane until drained.
            # --prepare/--apply are ignored here (drain handles both). --group is required.
            if not args.group:
                raise SystemExit("isa run --stage enrich: --group is required for the "
                                 f"{backend.NAME!r} backend (drains the group in one run)")
            vocab = _guard(load_vocab)
            collections_cfg = _guard(_load_collections)
            log_path = setup_logging("enrich")
            print(f"Logging to {_rel(log_path)}")
            totals = enrich.drain_enrich_group(
                env, run_cfg, collections_cfg, vocab, backend, args.group,
                lanes=[args.lane] if args.lane else None,
            )
            for lane_name, lane_info in totals["lanes"].items():
                if lane_info["stop_reason"] == "drained":
                    print(f"ENRICH_DRAINED group={args.group} lane={lane_name}")
                else:
                    print(f"enrich: no items applied for group {args.group} (lane={lane_name}) — "
                          f"stopping to avoid a no-progress loop. Check logs; resolve failures, "
                          f"then re-run.")
            return

        # agent-filled backends (claude-code/cowork): one prepare or apply step; the driving
        # session (or Cowork loop) runs the fill and re-invokes. --apply reads group from batch.json.
        if args.prepare and args.apply:
            raise SystemExit("isa run --stage enrich: pass exactly one of --prepare/--apply")
        if not args.apply and not args.group:
            raise SystemExit("isa run --stage enrich --prepare: --group is required")
        vocab = _guard(load_vocab)
        if args.apply:
            log_path = setup_logging("enrich-apply")
            print(f"Logging to {_rel(log_path)}")
            collections_cfg = _guard(_load_collections)
            with StageProgress("Enrich apply") as progress:
                try:
                    counts = enrich.apply(env, vocab=vocab, model=run_cfg.enrich.model,
                                          collections_cfg=collections_cfg, progress=progress)
                except FileNotFoundError as exc:
                    raise SystemExit(str(exc))
            print(f"Applied: {counts['written']} written, {counts['failed']} failed.")
            return
        # prepare (group guaranteed present by the guard above)
        log_path = setup_logging("enrich-prepare")
        print(f"Logging to {_rel(log_path)}")
        collections_cfg = _guard(_load_collections)
        with StageProgress("Enrich prepare") as progress:
            n = enrich.prepare(env, group=args.group, collections_cfg=collections_cfg, vocab=vocab,
                               char_budget=budgets.char_budget, max_items=budgets.max_items,
                               statuses=statuses, prompt_template=template,
                               kinds=kinds, image_token_budget=image_budget,
                               output_language=run_cfg.output_language, progress=progress)
        if n == 0:
            print(f"No items left to enrich in group {args.group} (lane={lane}).")
            # Stable machine token so an unattended prepare->fill->apply loop can detect
            # a drained group without matching the prose above.
            print(f"ENRICH_DRAINED group={args.group} lane={lane}")
        else:
            print(f"Prepared {n} items (lane={lane}) -> tmp/enrich/prompt.txt. In a Claude session: "
                  f'"Read tmp/enrich/prompt.txt and write tmp/enrich/results.json", '
                  f"then: isa run --stage enrich --apply")
        return

    if args.stage == "ingest":
        env = _guard(_load_env)
        collections_cfg = _guard(_load_collections)
        ensure_schema(env)
        log_path = setup_logging("ingest")
        print(f"Logging to {_rel(log_path)}")
        from insta_save.stages.ingest import run_ingest
        names = [args.collection] if getattr(args, "collection", None) else None
        confirmed = set(args.confirm_removed or [])
        with StageProgress("Ingest") as progress:
            r = run_ingest(env, collections_cfg=collections_cfg, names=names,
                           confirmed_removed=confirmed, headed=args.headed,
                           dry_run=args.dry_run, progress=progress)
        print(f"Ingest: {r['created']} created, {r['retagged']} retagged, "
              f"{r['backfilled']} backfilled, {r['degraded']} degraded, "
              f"{r['skipped_unsafe']} unsafe-skipped"
              f"{' (dry-run)' if args.dry_run else ''}.")
        return

    if args.stage == "select":
        env = _guard(_load_env)
        collections_cfg = _guard(_load_collections)
        log_path = setup_logging("select")
        print(f"Logging to {_rel(log_path)}")
        from insta_save.stages.select import run_select_stage
        with StageProgress("Select") as progress:
            r = run_select_stage(env, collections_cfg, progress,
                                 limit=args.limit, group=args.group,
                                 write_delay=env.notion_write_delay)
        print(f"Select: {r.get('queued', 0)} → Queued, "
              f"{r.get('deterministic_pending', 0)} left Imported (deterministic branch).")
        return

    if args.stage == "deterministic":
        env = _guard(_load_env)
        run_cfg = _guard(_load_run)
        collections_cfg = _guard(_load_collections)
        ensure_schema(env)
        from insta_save.stages import deterministic as det
        if run_cfg.deterministic_title_mode == "llm":
            # Deterministic titling reuses the enrich backend config — the user runs ONE
            # backend per run. Automated backends (local/api) fill the title batch
            # in-process via the enrich fill (which over-produces summary/tags fields the
            # deterministic apply ignores — harmless; det.apply consumes only `title`).
            from insta_save.backends import base
            backend = base.get_backend(run_cfg.enrich.backend)
            template = load_prompt(f"{det.PROMPT_VERSION}.txt")

            if backend.AUTOMATED:
                # local/api fill results.json in-process, so one invocation DRAINS the group:
                # prepare -> fill -> apply, looped until prepare batches no LLM-title items.
                if not args.group:
                    raise SystemExit("isa run --stage deterministic: --group is required for the "
                                     f"{backend.NAME!r} backend (drains the group in one run)")
                log_path = setup_logging("deterministic")
                print(f"Logging to {_rel(log_path)}")
                det_dir = Path(env.tmp_dir) / "deterministic"
                while True:
                    with StageProgress("Deterministic prepare") as progress:
                        r = det.prepare(env, group=args.group, collections_cfg=collections_cfg,
                                        language=run_cfg.output_language, prompt_template=template,
                                        max_items=run_cfg.max_items, progress=progress)
                    if r["batched"] == 0:
                        print(f"DETERMINISTIC_DRAINED group={args.group}")
                        break
                    backend.fill(env, run_cfg, det_dir)
                    with StageProgress("Deterministic apply") as progress:
                        try:
                            counts = det.apply(env, progress=progress)
                        except FileNotFoundError as exc:
                            raise SystemExit(str(exc))
                    print(f"Applied: {counts['written']} written, {counts['failed']} failed.")
                    # No-progress guard: prepare batched items but apply wrote none, so those
                    # items stay Imported and the next prepare re-selects them — would spin
                    # forever. Stop instead.
                    if counts["written"] == 0:
                        print(f"deterministic: no items applied for group {args.group} — "
                              f"stopping to avoid a no-progress loop.")
                        break
                return

            # agent-filled backends (claude-code/cowork): one prepare or apply step; the
            # driving session (or Cowork loop) runs the fill and re-invokes.
            if not (args.prepare or args.apply):
                raise SystemExit("isa run --stage deterministic: title_mode=llm requires "
                                 "--prepare or --apply")
            if args.prepare and args.apply:
                raise SystemExit("isa run --stage deterministic: pass exactly one of --prepare/--apply")
            if args.apply:
                log_path = setup_logging("deterministic-apply")
                print(f"Logging to {_rel(log_path)}")
                with StageProgress("Deterministic apply") as progress:
                    try:
                        counts = det.apply(env, progress=progress)
                    except FileNotFoundError as exc:
                        raise SystemExit(str(exc))
                print(f"Applied: {counts['written']} written, {counts['failed']} failed.")
                return
            if not args.group:
                raise SystemExit("isa run --stage deterministic --prepare: --group is required")
            log_path = setup_logging("deterministic-prepare")
            print(f"Logging to {_rel(log_path)}")
            with StageProgress("Deterministic prepare") as progress:
                r = det.prepare(env, group=args.group, collections_cfg=collections_cfg,
                                language=run_cfg.output_language, prompt_template=template,
                                max_items=run_cfg.max_items, progress=progress)
            if r["batched"] == 0:
                print(f"No caption-bearing items to title in group {args.group} "
                      f"({r['finalized_template']} finalized with template titles).")
            else:
                print(f"Prepared {r['batched']} titles -> tmp/deterministic/prompt.txt "
                      f"({r['finalized_template']} finalized, no caption). In a Claude session: "
                      f'"Read tmp/deterministic/prompt.txt and write tmp/deterministic/results.json", '
                      f"then: isa run --stage deterministic --apply")
            return
        # template mode (one-shot)
        log_path = setup_logging("deterministic")
        print(f"Logging to {_rel(log_path)}")
        with StageProgress("Deterministic") as progress:
            r = det.run_deterministic_stage(env, collections_cfg, progress,
                                            limit=args.limit, group=args.group,
                                            write_delay=env.notion_write_delay)
        print(f"Deterministic: {r.get('tagged', 0)} → Tagged, "
              f"{r.get('skipped_extract_path', 0)} skipped (extract path).")
        return

    if args.stage == "route":
        from cli.destinations import dispatch_route

        dispatch_route(args)
        return

    if args.stage == "knowledge":
        from cli.destinations import dispatch_distribute

        dispatch_distribute(args)
        return

    if args.stage == "meals":
        from cli.destinations import dispatch_recipe

        dispatch_recipe(args)
        return

    if args.stage == "research":
        from cli.destinations import dispatch_intel

        dispatch_intel(args)
        return
    raise SystemExit(f"isa run --stage {args.stage}: not implemented yet (v2 — see ARCHITECTURE.md)")


def _confirmed(args, refusal: str, question: str, yes_label: str, yes_hint: str) -> bool:
    """The attended write gate: --yes, else a prompt; a non-interactive run without --yes refuses."""
    if args.yes:
        return True
    if not sys.stdin.isatty():
        raise SystemExit(
            f"{refusal}: refusing to write without confirmation in a non-interactive "
            f"run — re-run in a terminal or pass --yes"
        )
    choice = tui.confirm_action(
        question,
        [(yes_label, "apply", yes_hint), ("Cancel — write nothing", "cancel", "write nothing")],
    )
    return choice == "apply"


def _has_collections() -> bool:
    """True if config/collections.json exists (patchable in tests)."""
    return Path("config/collections.json").exists()


def _nested_progress(label: str):
    """Factory for nested (level=1) StageProgress bars used by the sequencer's per-group stages."""
    from insta_save.helpers.observability import StageProgress, RULE_NESTED
    return StageProgress(label, width=RULE_NESTED, level=1)


def _dispatch_mode(args) -> None:
    """Run the pipeline in first-time or incremental mode (no --stage given)."""
    env = _guard(_load_env)
    if args.mode == "first-time":
        ensure_run_json()                      # seed claude-p default if run.json absent
    run_cfg = _load_run()
    if args.mode == "first-time":
        run_cfg = run_config_gate(run_cfg, select_mode=getattr(args, "select_mode", "inline"))
    # True cold start: a first-time real run with no collections.json yet. The pipeline's
    # front-fold discover builds it, so don't require it up front — defer the load and skip
    # the pre-run item-cap guardrail (an unpopulated DB has nothing to cap; the guardrail
    # re-engages on resume once collections.json exists). dry-run still needs it (it plans
    # against current state with no discover), so it falls through to the clean-exit path.
    cold_start = args.mode == "first-time" and not args.dry_run and not _has_collections()
    if cold_start:
        collections_cfg = None
    else:
        try:
            collections_cfg = _load_collections()
        except RuntimeError as exc:
            raise SystemExit(str(exc))   # clean actionable exit, not an uncaught traceback

    vocab = _guard(load_vocab_or_empty)
    backend = get_backend(run_cfg.enrich.backend)   # resolved AFTER the gate
    routes = load_routes()

    log_path = setup_logging("run")
    print(f"Logging to {_rel(log_path)}")

    # Preflight: backend reachable, Notion config present, engines importable, effort valid.
    preflight(env, run_cfg, stages={"extract", "enrich"})
    if not args.dry_run:
        ensure_schema(env)

    if not cold_start:
        # Guardrail cap: sum remaining (Imported+Queued+Extracted) across all groups as a
        # conservative pre-run planned count. Uses build_status (one query_all_pages pass) —
        # same cost as compute_plan's own query; no extra Notion round-trip.
        status_rows = build_status(env, collections_cfg)
        total_row = next((r for r in status_rows if r["group"] == "TOTAL"), None)
        planned = total_row["remaining"] if total_row else 0
        guardrails.check_item_cap(planned, run_cfg)

    reminder = guardrails.usage_reminder(run_cfg)
    if reminder:
        print(reminder)

    from insta_save.orchestrator.pipeline import run_pipeline
    from insta_save.orchestrator import run_control
    from insta_save.helpers.observability import flush_logs
    ig_username = env.ig_username or os.environ.get("IG_USERNAME", "")
    try:
        with run_control.RunControl(mode=args.mode):
            plan = run_pipeline(env, run_cfg, collections_cfg, vocab, backend, routes,
                                mode=args.mode, dry_run=args.dry_run,
                                select_mode=getattr(args, "select_mode", "inline"),
                                ig_username=ig_username, headed=args.headed,
                                fresh=args.fresh, progress_factory=_nested_progress)
    except TerminalBackendError as exc:
        flush_logs()
        print(f"\n⏹  stopped · {exc}")
        print(f"   This won't resolve by retrying now (usage limit / auth). "
              f"Resume later with: isa run --mode {args.mode}")
        return
    except (run_control.RunStopped, KeyboardInterrupt):
        flush_logs()
        print(f"⏹  stopped · resume with: isa run --mode {args.mode}")
        return
    _print_plan(plan, args.dry_run)


def _print_plan(plan, dry_run: bool) -> None:
    """Print the returned plan: one line per GroupStep, then a gate or done message."""
    label = " (dry-run)" if dry_run else ""
    for step in plan.steps:
        print(f"  {step.group}: {step.action} — {step.detail}")

    skipped = getattr(plan, "skipped", [])
    if skipped:
        print("\n⚠  skipped (no forward progress — re-run to retry, "
              "or `isa status --retry-failed` for items marked Failed):")
        for s in skipped:
            print(f"  - {s['group']} ({s['action']}): {s['reason']}")

    # Deliberately NOT a warning: these items have nowhere to go until their destination
    # exists, so flagging them as a problem every run is what drowned out real stalls.
    unmapped = getattr(plan, "unmapped", [])
    if unmapped:
        total = sum(u["unrouted"] for u in unmapped)
        print(
            f"\n·  no routing mapping yet ({total} Tagged item(s) in "
            f"{len(unmapped)} group(s)) — nothing to route until a rule exists:"
        )
        for u in unmapped:
            print(f"  - {u['group']}: {u['unrouted']} Tagged, no matching rule")

    if plan.done:
        print(f"All groups complete.{label}")
        return

    na = plan.next_action
    if na is None:
        return

    if not na.automated:
        if na.action == "calibrate":
            # Reached only in --dry-run: a real --mode run handles calibrate inline
            # (the gate samples, the backend drafts, you lock — then enrich continues).
            print(
                f"\nNEXT{label}: {na.group} — {na.detail}\n"
                f"  The interactive calibrate gate runs inline on the next "
                f"`isa run --mode first-time` (without --dry-run): the backend drafts a "
                f"vocab, you review/lock it into config/tags.json, then enrich continues."
            )
        else:
            # agent-filled enrich gate
            print(
                f"\nNEXT (manual){label}: {na.group} — {na.detail}\n"
                f"  Run: isa run --stage enrich --prepare --group {na.group!r}\n"
                f"  Then fill tmp/enrich/prompt.txt → tmp/enrich/results.json, "
                f"and: isa run --stage enrich --apply"
            )
    else:
        # Should not normally reach here post-loop (no-progress guard fired)
        print(f"\nNext: {na.group} — {na.detail}{label}")


def _setup_names(raw: str | None, valid: tuple[str, ...]) -> list[str]:
    parts = [part.strip() for part in (raw or "").split(",") if part.strip()]
    if unknown := [part for part in parts if part not in (*valid, "all")]:
        raise SystemExit(
            f"isa setup --with: unknown {', '.join(unknown)} — use {', '.join(valid)} or all"
        )
    if "all" in parts:
        return list(valid)
    return [name for name in valid if name in parts]


_SETUP_ERRORS = (RuntimeError, FileNotFoundError, ValueError, KeyError, NotionClientErrorBase)


def _setup_parent(page: str | None, env_path: Path) -> tuple[str, bool]:
    """The page to build under, and whether `.env` already stores it.

    `--page` or the stored page; two different pages are refused."""
    stored_raw = (dotenv_values(env_path).get("NOTION_PARENT_PAGE_ID") or "").strip()
    try:
        given = parse_page_id(page) if page else None
    except ValueError as exc:
        raise SystemExit(f"isa setup: --page: {exc}")
    try:
        stored = parse_page_id(stored_raw) if stored_raw else None
    except ValueError as exc:
        raise SystemExit(f"isa setup: NOTION_PARENT_PAGE_ID in .env: {exc}")
    if given and stored and given != stored:
        raise SystemExit(
            f"isa setup: --page ({given}) is not the page stored as NOTION_PARENT_PAGE_ID "
            f"({stored}). Use the stored page, or change that line in .env yourself"
        )
    if not (given or stored):
        raise SystemExit('isa setup: pass --page "<link to your Notion page>"')
    return given or stored, stored is not None


_SETUP_CHECKS = {
    "knowledge": "Knowledge Extract: add missing columns; sample topics and the guard file "
    "only if the topics database has no pages",
    "meals": "Meal Planning: add missing columns and the Recipes/Ingredients relations",
    "research": "Biz Research Log: add missing columns, options and the archive relation",
}


def _print_setup_plan(plan, sections, copies, help_gaps, names, parent_stored) -> None:
    print("Setup plan:")
    env_keys = [] if parent_stored else ["NOTION_PARENT_PAGE_ID"]
    env_keys += plan["databases"]
    if env_keys:
        print(f"  fill in .env (only empty lines): {', '.join(env_keys)}")
    if plan["sections"]:
        headings = {section.key: section.heading for section in sections}
        print(f"  add sections: {', '.join(headings[key] for key in plan['sections'])}")
    for section in sections:
        titles = [spec.title for spec in section.databases if spec.env_key in plan["databases"]]
        if titles:
            print(f"  create databases under {section.heading}: {', '.join(titles)}")
    if plan["intro"]:
        print("  add the intro line and the ISA Help page")
    elif help_gaps:
        print("  add the missing passages to the ISA Help page")
    if copies:
        print(f"  copy example configs (never over a file you have): {', '.join(copies)}")
    for name in names:
        print(f"  check {_SETUP_CHECKS[name]}")


def _print_setup_result(
    created, written, copied, help_result, summary, sections, guard_file
) -> None:
    print("Setup done.")
    titles = {spec.env_key: spec.title for section in sections for spec in section.databases}
    for env_key in created:
        print(f"  created database: {titles[env_key]}")
    if help_result["created"]:
        print("  created the ISA Help page")
    for part, tiers in help_result["added"].items():
        print(f"  added to ISA Help ({part}): {', '.join(tiers)}")
    if written:
        print(f"  wrote to .env: {', '.join(written)}")
    if copied:
        print(f"  copied config files: {', '.join(f'config/{name}.json' for name in copied)}")
    for name, result in summary.items():
        if result.get("schema"):
            print(f"  {name}: columns and relations added")
        if result.get("sample_topics"):
            print(f"  {name}: sample topics created: {', '.join(result['sample_topics'])}")
        if result.get("guard_file"):
            print(f"  {name}: created the guard file {guard_file}")
        if result.get("note"):
            print(f"  {name}: {result['note']}")
    print("Next:")
    print("  1. isa discover            (find your Instagram collections)")
    print("  2. isa run --mode first-time")
    if summary:
        print("  Then add topic rules for your own tags to config/routes.json after calibrate.")


def _dispatch_setup(args) -> None:
    """`isa setup`: build the Notion workspace under one connected page, then fill `.env`."""
    from cli import destinations as tier_two

    env_path = _REPO_ROOT / ".env"
    config_dir = Path("config")
    names = _setup_names(args.with_names, tier_two.WORKSPACE_NAMES)
    env = _guard(_load_env)
    if not env.notion_token:
        raise SystemExit("isa setup: NOTION_TOKEN is empty — put your integration token in .env")
    parent_id, parent_stored = _setup_parent(args.page, env_path)
    sections = [ARCHIVE_SECTION, *tier_two.workspace_sections(names)]
    examples = ["run", *tier_two.workspace_examples(names)]
    copies = [name for name in examples if not (config_dir / f"{name}.json").exists()]
    if missing := [name for name in examples if not (config_dir / f"{name}.example.json").exists()]:
        raise SystemExit(
            "isa setup: run isa setup from the repo folder "
            f"(config/{missing[0]}.example.json not found)"
        )
    readme = (_REPO_ROOT / "README.md").read_text(encoding="utf-8")
    tiers = ["archive", *names]

    client = Client(auth=env.notion_token)
    try:
        plan = plan_workspace(client, parent_id, sections, env_path)
        help_gaps = help_missing(client, parent_id, readme, tiers)
    except _SETUP_ERRORS as exc:
        raise SystemExit(f"isa setup: {exc}")
    if not (any(plan.values()) or copies or help_gaps or names or not parent_stored):
        print("Nothing to set up — the workspace is already in place.")
        return
    _print_setup_plan(plan, sections, copies, help_gaps, names, parent_stored)
    if not _confirmed(
        args,
        "isa setup",
        "Build the workspace as planned?",
        "Apply the setup",
        "create what is missing; nothing existing is changed",
    ):
        print("Cancelled — nothing written.")
        return

    try:
        written = fill_env_values(env_path, {"NOTION_PARENT_PAGE_ID": parent_id})
        copied = copy_examples(config_dir, examples)
        created, help_page_id = apply_workspace(client, parent_id, plan, sections, env_path)
        written += list(created)
        env = dataclasses.replace(
            env, **{_SETUP_ENV_FIELDS[key]: value for key, value in created.items()}
        )
        ensure_schema(env)
        summary = tier_two.finish_workspace(env, names, config_dir) if names else {}
        help_result = ensure_help(client, parent_id, readme, tiers, help_page_id)
    except _SETUP_ERRORS as exc:
        raise SystemExit(
            f"isa setup: {exc}\nWhat was already created is kept and its ids are in .env — "
            "fix this and run isa setup again."
        )
    _print_setup_result(
        created, written, copied, help_result, summary, sections, env.kb_user_blocks
    )


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        refuse_renamed_config(Path("config"))
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if args.command == "run":
        if args.add_columns and args.stage not in ("knowledge", "meals", "research"):
            raise SystemExit(
                "isa run --add-columns: only with --stage knowledge, meals or research"
            )
        if args.stage is None:
            _dispatch_mode(args)
            return
        dispatch_run(args)
        return
    if args.command == "setup":
        _dispatch_setup(args)
        return
    if args.command == "discover":
        env = _guard(_load_env)
        ig_username = args.ig_username or env.ig_username
        log_path = setup_logging("discover")
        print(f"Logging to {_rel(log_path)}")
        from insta_save.stages.discover import run_discover
        names = [args.collection] if args.collection else None
        try:
            summary = run_discover(env, ig_username=ig_username,
                                   collections_path="config/collections.json",
                                   data_dir=env.data_dir, headed=args.headed,
                                   fresh=args.fresh, names=names)
        except RuntimeError as exc:
            raise SystemExit(str(exc))
        print(f"Discover: {len(summary['new'])} new, {len(summary['missing'])} missing, "
              f"index_complete={summary['index_complete']}, skipped={summary['skipped']}")
        return
    if args.command == "backup":
        env = _guard(_load_env)
        collections_cfg = _guard(_load_collections)
        log_path = setup_logging("backup")
        print(f"Logging to {_rel(log_path)}")
        out_dir = Path(env.data_dir) / "backups"
        if args.restore_check:
            # Find the newest backup file (ts format sorts lexically = chronologically).
            candidates = sorted(out_dir.glob("notion-*.json")) if out_dir.exists() else []
            if not candidates:
                print("Restore-check: no backup file found. Run `isa backup` first.")
                return
            newest = candidates[-1]
            result = restore_check(env, newest, collections_cfg)
            if result["ok"]:
                print(f"Restore-check: OK ({result['count']} pages match)")
            else:
                print(f"Restore-check: MISMATCH ({len(result['mismatches'])} issue(s), "
                      f"backup count={result['count']})")
                for m in result["mismatches"]:
                    print(f"  - {m}")
        else:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            path = backup(env, out_dir=out_dir, ts=ts)
            # Re-read count from the written file so we don't need backup() to return it.
            written_count = json.loads(path.read_text(encoding="utf-8"))["count"]
            print(f"Backup: wrote {path} ({written_count} pages)")
        return
    if args.command == "status":
        env = _guard(_load_env)
        collections_cfg = _guard(_load_collections)
        setup_logging("status")
        if args.retry_failed:
            r = _retry_failed(env)
            print(f"Retry: requeued {r['requeued']} Failed items "
                  f"({r['to_extracted']}→Extracted, {r['to_queued']}→Queued).")
            return
        rows = build_status(env, collections_cfg)
        _print_status_table(rows)
        return
    raise SystemExit(f"isa {args.command}: not implemented yet (v2 scaffold — see ARCHITECTURE.md)")


if __name__ == "__main__":
    main()
