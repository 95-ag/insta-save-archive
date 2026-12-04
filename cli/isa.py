"""isa — Insta-Save v2 CLI entrypoint. Arg surface only; stages are stubbed until built."""

import argparse
from dataclasses import asdict
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from insta_save.config.env import load_env as _load_env
from insta_save.config.run import load_run_config as _load_run
from insta_save.config.collections import load_collections as _load_collections
from insta_save.config.tags import load_vocab, load_vocab_or_empty
from insta_save.adapters.notion import ensure_schema
from insta_save.destinations.recipes.config import load_recipes
from insta_save.helpers import tui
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

STAGES = ["discover", "ingest", "select", "extract", "calibrate", "enrich", "deterministic",
          "route", "distribute", "recipe", "intel"]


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

def _distribute_label(source_id, title) -> str:
    """Display text for an item preview line: the title, or the source_id when there is
    none (never a placeholder — see data-integrity.md)."""
    return title if title is not None else source_id


def _format_distribute_preview(preview) -> str:
    """Render an ApplyPreview compactly: counts for what is placed, then the item lists a
    reviewer must check by hand (skipped, left out) and any guard violation apply would refuse
    on. Placed items are only counted — the diff already shows what changed."""
    if not (preview.placed or preview.skipped or preview.unplaced or preview.tables):
        lines = ["  No page content changes"]
    else:
        lines = [f"  placed: {len(preview.placed)}", f"  tables: {preview.tables}"]
    if preview.skipped:
        lines.append(
            f"  skipped as already covered, will be marked Distributed ({len(preview.skipped)}):"
        )
        for source_id, title, reason in preview.skipped:
            suffix = f" — {reason}" if reason else ""
            lines.append(f"    - {_distribute_label(source_id, title)}{suffix}")
    if preview.unplaced:
        lines.append(
            f"  ⚠ in no op — content is not on the page, will stay Routed "
            f"({len(preview.unplaced)}):"
        )
        for source_id, title in preview.unplaced:
            lines.append(f"    - {_distribute_label(source_id, title)}")
    if preview.violations:
        lines.append(f"  ⚠ guard violations — apply will refuse ({len(preview.violations)}):")
        for problem in preview.violations:
            lines.append(f"    - {problem}")
    return "\n".join(lines)


_REBUILD_RESETS = ("Distributed", "Misrouted")


def _format_rebuild_preview(preview) -> str:
    """Render a RebuildPreview: what goes, what stays, and the items grouped by what rebuild
    will do to them (reset to Routed, or lose only their relation)."""
    lines = [
        f"  ISA blocks to remove: {preview.isa_blocks}",
        f"  merged blocks cut back to your text: {preview.merged_tails}",
        f"  your blocks kept: {preview.user_blocks_kept}",
    ]
    if preview.headings_emptied:
        lines.append(f"  headings left empty by this, removed ({len(preview.headings_emptied)}):")
        lines.extend(f"    - {heading!r}" for heading in preview.headings_emptied)
    if preview.unrecorded_merged:
        lines.append(
            f"  ⚠ your blocks carrying an item link with no recorded prefix, left as they are "
            f"with their items ({len(preview.unrecorded_merged)}): "
            + ", ".join(preview.unrecorded_merged)
        )
    resets = [row for row in preview.items if row[2] in _REBUILD_RESETS]
    relation_only = [row for row in preview.items if row[2] not in _REBUILD_RESETS]
    if resets:
        by_status: dict = {}
        for source_id, title, status in resets:
            by_status.setdefault(status, []).append((source_id, title))
        lines.append(f"  items to reset to Routed ({len(resets)}):")
        for status in sorted(by_status):
            lines.append(f"    {status}:")
            for source_id, title in by_status[status]:
                lines.append(f"      - {_distribute_label(source_id, title)}")
    if relation_only:
        lines.append(f"  items whose relation is removed only ({len(relation_only)}):")
        for source_id, title, status in relation_only:
            lines.append(f"    - {_distribute_label(source_id, title)} ({status})")
    return "\n".join(lines)


def _decided_by_line(decided: dict) -> str:
    """Render the "how was the route decided" breakdown shared by the route and reroute
    summaries: how many items' destinations were actually changed by the item's primary
    topic versus decided by plain by_tag/collection/group order (review fix round 1)."""
    line = (
        f"  decided by primary topic: {decided.get('primary', 0)}, "
        f"by rule order: {decided.get('order', 0)}"
    )
    if "boundary" in decided:
        line += f", by boundary: {decided['boundary']}"
    return line


def _boundary_change_lines(changes: list[dict]) -> list[str]:
    """One line per item the boundary check sent somewhere other than the tags did."""
    return [
        f"  {c['title'] or c['source_id']}: {c['from_target'] or '(none)'} → "
        f"{c['to_target'] or 'stays Tagged'} — {c['reason']}"
        for c in changes
    ]


def _build_route_key(env, collections_cfg) -> list[str]:
    """Build and freeze the route answer key from live Notion; returns the lines to print."""
    from insta_save.adapters.notion import query_by_status
    from insta_save.routing import evaluate as route_eval
    from insta_save.routing.notion import query_knowledge_boundaries

    path = Path(env.data_dir) / "route-answer-key.json"
    if path.exists():
        raise SystemExit(f"{path} exists — the answer key is frozen; delete it to rebuild")
    items = query_by_status(env, "Routed") + query_by_status(env, "Distributed")
    pages = query_knowledge_boundaries(env)
    key = route_eval.build_answer_key(items, pages, load_routes(), collections_cfg)
    route_eval.write_answer_key(path, key)
    return [
        f"wrote {_rel(str(path))} ({len(key)} items from {len(items)} read)",
        *route_eval.key_report(key),
    ]


def _evaluate_route_key(env, run_cfg) -> list[str]:
    """Run the boundary check over the frozen answer key and score it; returns the lines to
    print. Writes only the report file under DATA_DIR/route-eval/."""
    from insta_save.routing import boundary as route_boundary
    from insta_save.routing import evaluate as route_eval
    from insta_save.routing import stage as route
    from insta_save.routing.notion import query_knowledge_boundaries

    key_path = Path(env.data_dir) / "route-answer-key.json"
    if not key_path.exists():
        raise SystemExit(
            f"{key_path} not found — build it first: isa run --stage route --build-key"
        )
    key = route_eval.load_answer_key(key_path)
    items = [
        {"page_id": k.page_id, "title": k.title, "summary": k.summary, "tags": k.tags} for k in key
    ]
    proposals = {k.page_id: k.tag_route for k in key}
    decisions = route_boundary.check_boundaries(
        items,
        proposals,
        query_knowledge_boundaries(env),
        refuse=set(run_cfg.distribute.refuse_pages),
        model=run_cfg.route.model,
        batch_size=run_cfg.route.batch_size,
        keep=route._failed_reply_path(env),
    )
    report = route_eval.score(key, decisions)
    out = Path(env.data_dir) / "route-eval" / f"{datetime.now():%Y%m%d-%H%M}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(asdict(report), indent=2, ensure_ascii=False, default=str) + "\n",
        encoding="utf-8",
    )
    return [*route_eval.format_report(report), f"wrote {_rel(str(out))}"]


def _format_reroute_summary(r: dict, dry_run: bool) -> str:
    """Render a run_reroute_stage result: the headline counts, how the moved items' new
    targets were decided, then one line per old -> new move so a reviewer can confirm only
    the intended items shifted."""
    headline = (
        f"Reroute: {r.get('rerouted', 0)} rerouted, {r.get('unrouted', 0)} back to Tagged "
        f"(no route), {r.get('unchanged', 0)} unchanged"
    )
    if r.get("skipped_stale", 0):
        headline += f", {r['skipped_stale']} skipped (stale)"
    if r.get("failed", 0):
        headline += f", {r['failed']} failed"
    headline += f"{' (dry-run)' if dry_run else ''}."
    lines = [headline, _decided_by_line(r.get("decided_by", {}))]
    moves = r.get("moves", {})
    for (old, new), count in sorted(moves.items(), key=lambda kv: (kv[0][0] or "", kv[0][1] or "")):
        lines.append(f"  {old or '(none)'} → {new or 'Tagged'} : {count}")
    return "\n".join(lines)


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
                          "intel: limit to these source ids, comma-separated")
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
                     help="distribute: the route_target page name to ingest into")
    run.add_argument("--rebuild", action="store_true",
                     help="distribute: remove ISA's entries from --target, keep your text, "
                          "reset its items to Routed")
    run.add_argument("--tables", action="store_true",
                     help="distribute: run only the table pass on --target (no new items)")
    run.add_argument("--boundary-check", action="store_true",
                     help="route: let each page's Boundary check the tags' page (a --dry-run asks "
                          "the model and saves its moves; the live run replays them)")
    run.add_argument("--reroute", action="store_true",
                     help="route: re-evaluate already-Routed items against the current routes.json")
    run.add_argument("--setup", action="store_true",
                     help="intel: one-off Intelligence Database schema setup")
    run.add_argument("--accept-possible", default=None,
                     help="intel --apply: comma-separated source ids whose possible match (a "
                          "name, handle or shop-domain key match to one of your rows) is accepted")
    run.add_argument("--yes", action="store_true",
                     help="skip the confirmation for distribute, recipe and intel --apply, "
                          "distribute --rebuild and intel --setup")

    st = sub.add_parser("status", help="Per-group counts: imported/extracted/tagged/failed/left.")
    st.add_argument("--retry-failed", action="store_true",
                    help="Requeue all Failed items back to their inferred prior status.")
    bk = sub.add_parser("backup", help="Snapshot Notion to JSON.")
    bk.add_argument("--restore-check", action="store_true")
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
            template = Path("prompts/enrich_vision_v2.1.txt").read_text(encoding="utf-8")
            image_budget = budgets.image_token_budget
        else:
            kinds = {"Reel", "IGTV"}
            template = Path("prompts/enrich_v2.1.txt").read_text(encoding="utf-8")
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
            template = Path(f"prompts/{det.PROMPT_VERSION}.txt").read_text(encoding="utf-8")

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
        env = _guard(_load_env)
        collections_cfg = _guard(_load_collections)
        if args.build_key:  # before ensure_schema: this path writes nothing to Notion
            for line in _build_route_key(env, collections_cfg):
                print(line)
            return
        if args.evaluate:  # model calls, but no Notion write
            run_cfg = _guard(_load_run)
            for line in _evaluate_route_key(env, run_cfg):
                print(line)
            return
        ensure_schema(env)
        from insta_save.routing.stage import run_route_stage, run_reroute_stage
        routes = load_routes()
        log_path = setup_logging("route")
        print(f"Logging to {_rel(log_path)}")
        if args.reroute:
            try:
                with StageProgress("Reroute") as progress:
                    r = run_reroute_stage(
                        env, routes, collections_cfg, progress,
                        limit=args.limit, group=args.group,
                        source_id=args.source_id, dry_run=args.dry_run,
                        run_cfg=_guard(_load_run), boundary_check=args.boundary_check,
                        write_delay=0 if args.dry_run else env.notion_write_delay)
            except RuntimeError as exc:
                raise SystemExit(str(exc))
            print(_format_reroute_summary(r, args.dry_run))
            for line in _boundary_change_lines(r.get("boundary_changes", [])):
                print(line)
            return
        try:
            with StageProgress("Route") as progress:
                r = run_route_stage(env, routes, collections_cfg, progress,
                                    limit=args.limit, group=args.group,
                                    source_id=args.source_id, dry_run=args.dry_run,
                                    run_cfg=_guard(_load_run),
                                    boundary_check=args.boundary_check,
                                    write_delay=0 if args.dry_run else env.notion_write_delay)
        except RuntimeError as exc:
            raise SystemExit(str(exc))
        print(f"Route: {r.get('routed', 0)} → Routed, {r.get('unrouted', 0)} left Tagged "
              f"(no mapping){' (dry-run)' if args.dry_run else ''}.")
        # Suppressed when nothing routed: the breakdown would be all zeros. Pinned by
        # test_route_summary_omits_the_decided_by_breakdown_when_nothing_routed.
        if r.get("routed", 0):
            print(_decided_by_line(r.get("decided_by", {})))
        for line in _boundary_change_lines(r.get("boundary_changes", [])):
            print(line)
        return

    if args.stage == "distribute":
        from insta_save.backends import base
        from insta_save.helpers.observability import flush_logs
        from insta_save.destinations.knowledge_extract import stage as distribute

        # Validate before loading anything — a bad invocation must not touch real config.
        if args.rebuild and args.apply:
            raise SystemExit(
                "isa run --stage distribute: --rebuild and --apply cannot be combined"
            )
        if args.tables and args.rebuild:
            raise SystemExit(
                "isa run --stage distribute: --tables and --rebuild cannot be combined"
            )
        if not args.target:
            raise SystemExit("isa run --stage distribute: --target '<page name>' is required")
        env = _guard(_load_env)
        ensure_schema(env)
        run_cfg = _guard(_load_run)
        version = f"{run_cfg.distribute.model}/{env.distribute_version}"
        log_path = setup_logging("distribute")
        print(f"Logging to {_rel(log_path)}")

        try:
            if args.rebuild:
                review = distribute.rebuild_preview(env, target=args.target)
                print(_format_rebuild_preview(review))
                if not (review.isa_blocks or review.merged_tails or review.items):
                    print(f"Nothing to rebuild for {args.target!r}.")
                    return

                resets = sum(1 for row in review.items if row[2] in _REBUILD_RESETS)
                if args.yes:
                    proceed = True
                elif not sys.stdin.isatty():
                    raise SystemExit(
                        "isa run --stage distribute --rebuild: refusing to change Notion "
                        "without confirmation in a non-interactive run — re-run in a "
                        "terminal or pass --yes"
                    )
                else:
                    choice = tui.confirm_action(
                        f"Rebuild {args.target!r}? This removes ISA's entries, keeps your "
                        f"text, resets {resets} item(s) to Routed.",
                        [
                            ("Rebuild this page", "rebuild",
                             "remove ISA's entries and reset its items to Routed"),
                            ("Cancel — change nothing", "cancel", "write nothing"),
                        ],
                    )
                    proceed = choice == "rebuild"

                if not proceed:
                    print("Cancelled — nothing changed.")
                    return

                counts = distribute.rebuild(env, target=args.target)
                print(f"Rebuilt {args.target!r}: {counts['items_reset']} item(s) reset to "
                      f"Routed, {counts['relations_removed']} relation(s) removed, "
                      f"{counts['isa_blocks_trashed']} ISA block(s) trashed, "
                      f"{counts['tails_stripped']} merged block(s) cut back, "
                      f"{counts['headings_trashed']} emptied heading(s) trashed.")
                if counts["kept_distributed"]:
                    print(f"  {counts['kept_distributed']} item(s) stay Distributed — their "
                          "link sits in a block of yours.")
                print("  Trashed blocks are restorable from Notion's trash. Re-running after a "
                      "partial failure is safe.")
                return

            if args.apply:
                review = distribute.preview(env, target=args.target)
                print(_format_distribute_preview(review))
                if review.violations:
                    proposal = distribute.staging_dir(env, args.target) / "proposal.json"
                    raise SystemExit(
                        f"isa run --stage distribute --apply: refusing — "
                        f"{len(review.violations)} violation(s) in the proposal; fix "
                        f"{_rel(proposal)} or re-run fill"
                    )

                if args.yes:
                    proceed = True
                elif not sys.stdin.isatty():
                    raise SystemExit(
                        "isa run --stage distribute --apply: refusing to write without "
                        "confirmation in a non-interactive run — re-run in a terminal or "
                        "pass --yes"
                    )
                else:
                    proceed = False
                    first = tui.confirm_action(
                        "Review or apply?",
                        [
                            ("Review the diff first", "review", "print the diff, then ask again"),
                            ("Apply now", "apply", "write the entries and item changes to the page"),
                            ("Cancel — write nothing", "cancel",
                             "keep the staged files, write nothing"),
                        ],
                    )
                    if first == "apply":
                        proceed = True
                    elif first == "review":
                        print(review.diff_text)
                        while True:
                            choice = tui.confirm_action(
                                f"Apply these changes to {args.target!r}?",
                                [
                                    ("Apply these changes", "apply",
                                     "write the entries and item changes to the page"),
                                    ("Show the full diff", "diff",
                                     "print the unified diff, then ask again"),
                                    ("Cancel — write nothing", "cancel",
                                     "keep the staged files, write nothing"),
                                ],
                            )
                            if choice == "diff":
                                print(review.diff_text)
                                continue
                            proceed = choice == "apply"
                            break

                if not proceed:
                    d = distribute.staging_dir(env, args.target)
                    print(f"Cancelled — nothing written; staged files kept in {_rel(d)}.")
                    return

                counts = distribute.apply(env, target=args.target, version=version)
                print(f"Distributed: {counts['placed']} placed, {counts['skipped']} already "
                      f"covered.")
                if counts.get("unaccounted", 0):
                    print(f"  {counts['unaccounted']} item(s) appeared in no op and were left "
                          f"Routed for the next run — see the log.")
                if counts.get("unverified", 0):
                    print(f"  {counts['unverified']} placed item(s) had no link on the page and "
                          f"were left Routed — see the log.")
                return

            routes = load_routes()
            vocab = _guard(load_vocab)
            budgets = base.get_backend(run_cfg.distribute.backend).batch_budgets(run_cfg)
            n = distribute.prepare(
                env, target=args.target, routes=routes, vocab=vocab, budgets=budgets,
                version=version, refuse_pages=run_cfg.distribute.refuse_pages,
                stage_empty=args.tables)
            if n == 0 and not args.tables:
                print(f"Nothing left to distribute for {args.target!r}.")
                return
            result = distribute.fill(
                env, target=args.target, routes=routes, vocab=vocab, budgets=budgets,
                model=run_cfg.distribute.model,
                template=Path("prompts/distribute_v3.0.txt").read_text(encoding="utf-8"),
                tables_template=Path("prompts/distribute_tables_v1.0.txt").read_text(
                    encoding="utf-8"),
                widen_tables=run_cfg.distribute.widen_tables, tables_only=args.tables)
            d = distribute.staging_dir(env, args.target)
            print(_format_distribute_preview(distribute.preview(env, target=args.target)))
            if result.get("failed_chunks"):
                print(
                    f"  ⚠ {result['failed_chunks']} of {result['calls']} call(s) failed after "
                    f"retries — their items are NOT in this proposal and stay Routed. "
                    f"Re-run after applying to pick them up; see the log."
                )
            print(f"Staged {n} items in {result['calls']} call(s) -> {_rel(d)}\n"
                  f"  Review {_rel(d / 'review.txt')} and {_rel(d / 'diff.txt')}, then:\n"
                  f"  isa run --stage distribute --target {args.target!r} --apply")
            print("Nothing has been written to the page yet.")
            return
        except TerminalBackendError as exc:
            flush_logs()
            print(f"\n⏹  stopped · {exc}")
            print("   This won't resolve by retrying now (usage limit / auth). "
                  f"Resume later with: isa run --stage distribute --target {args.target!r}"
                  f"{' --apply' if args.apply else ''}")
            return
        except (RuntimeError, ValueError) as exc:
            raise SystemExit(str(exc))

    if args.stage == "recipe":
        from insta_save.helpers.observability import flush_logs
        from insta_save.destinations.recipes import stage as recipes

        env = _guard(_load_env)
        if not env.notion_recipe_database_id:
            raise SystemExit(
                "isa run --stage recipe: NOTION_RECIPE_DATABASE_ID is not set — point it at the "
                "recipe database"
            )
        ensure_schema(env)
        cfg = _guard(load_recipes)
        run_cfg = _guard(_load_run)
        version = f"{run_cfg.recipe.model}/{env.recipe_version}"
        log_path = setup_logging("recipe")
        print(f"Logging to {_rel(log_path)}")

        try:
            if args.apply:
                if args.yes:
                    proceed = True
                elif not sys.stdin.isatty():
                    raise SystemExit(
                        "isa run --stage recipe --apply: refusing to write without confirmation "
                        "in a non-interactive run — re-run in a terminal or pass --yes"
                    )
                else:
                    choice = tui.confirm_action(
                        f"Create the staged recipe rows in {cfg.target!r}?",
                        [
                            ("Create these rows", "apply", "write one new row per staged proposal"),
                            (
                                "Cancel — write nothing",
                                "cancel",
                                "keep the staged files, write nothing",
                            ),
                        ],
                    )
                    proceed = choice == "apply"
                if not proceed:
                    d = recipes.staging_dir(env)
                    print(f"Cancelled — nothing written; staged files kept in {_rel(d)}.")
                    return
                counts = recipes.apply(env, cfg=cfg, version=version)
                print(
                    f"Recipes: {counts['created']} row(s) created, "
                    f"{counts['misrouted']} misrouted."
                )
                if counts.get("failed"):
                    print(
                        f"  ⚠ {counts['failed']} row(s) failed to write and stay Routed — "
                        f"see the log."
                    )
                return

            n = recipes.prepare(env, cfg=cfg, version=version)
            if n == 0:
                print(f"Nothing left to turn into a recipe for {cfg.target!r}.")
                return
            result = recipes.fill(
                env,
                cfg=cfg,
                model=run_cfg.recipe.model,
                template=Path("prompts/recipe_v1.0.txt").read_text(encoding="utf-8"),
            )
            d = recipes.staging_dir(env)
            print(
                f"Staged {n} item(s): {result['proposed']} recipe(s), "
                f"{result['rejected']} not a recipe -> {_rel(d)}"
            )
            if result.get("unanswered"):
                print(f"  ⚠ {result['unanswered']} item(s) got no reply and stay Routed.")
            print(
                f"  Review {_rel(d / 'proposals.json')} and {_rel(d / 'rejections.json')}, then:\n"
                f"  isa run --stage recipe --apply"
            )
            print("Nothing has been written to Notion yet.")
            return
        except TerminalBackendError as exc:
            flush_logs()
            print(f"\n⏹  stopped · {exc}")
            print(
                "   This won't resolve by retrying now (usage limit / auth). "
                "Resume later with: isa run --stage recipe"
            )
            return
        except (RuntimeError, ValueError) as exc:
            raise SystemExit(str(exc))
    if args.stage == "intel":
        _dispatch_intel(args)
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


def _split_ids(raw: str | None) -> set[str] | None:
    return {part.strip() for part in raw.split(",") if part.strip()} if raw else None


def _print_intel_preview(staging: Path) -> None:
    """What `--apply` will do, from the dry run's preview.json — the review the apply gate needs."""
    path = staging / "preview.json"
    if not path.exists():
        return
    pv = json.loads(path.read_text(encoding="utf-8"))
    print(
        f"  new brand rows {len(pv['new_brand'])} · matched {len(pv['matched'])} · "
        f"possible {len(pv['possible'])} · lessons {len(pv['lessons'])} · "
        f"neither {len(pv['none'])}"
    )
    for p in pv["possible"]:
        print(f"    possible: {p['source_id']} {p['name']!r} ~ your row {p['row']!r}")
    if pv["possible"]:
        print(
            "  ⚠ a possible match becomes a NEW row unless its source id is passed to "
            "--accept-possible"
        )
    for column, value in pv["missing_options"]:
        print(f"    no option {value!r} in {column} — dropped")
    for d in pv["disagreements"]:
        print(f"    kept your {d['column']} on {d['row']!r}; the save said {d['value']!r}")


def _dispatch_intel(args) -> None:
    from insta_save.destinations.biz_research_log import notion as notion_intel
    from insta_save.helpers.observability import flush_logs
    from insta_save.destinations.biz_research_log.handoff import build_handoff
    from insta_save.destinations.biz_research_log import stage as intel

    env = _guard(_load_env)
    if not env.notion_intel_database_id:
        raise SystemExit(
            "isa run --stage intel: NOTION_RESEARCH_DATABASE_ID is not set — point it at the "
            "Intelligence Database (and share that database with the integration)"
        )
    ensure_schema(env)
    run_cfg = _guard(_load_run)
    log_path = setup_logging("intel")
    print(f"Logging to {_rel(log_path)}")
    try:
        if args.setup:
            plan = notion_intel.plan_intel_schema(env)
            print(f"Schema setup plan: {plan}")
            if not any(plan.values()):
                print("Nothing to set up — the schema is already in place.")
                return
            if not _confirmed(
                args,
                "isa run --stage intel --setup",
                "Change the Intelligence Database schema as planned?",
                "Apply the setup",
                "rename the title, add the status and relation",
            ):
                print("Cancelled — nothing written.")
                return
            result = notion_intel.apply_intel_schema(env, plan, Path(env.data_dir) / "idb")
            print(f"Schema setup done: {result}")
            return

        if args.apply:
            if not (intel.staging_dir(env) / "replies.json").exists():
                print("nothing staged — run isa run --stage intel first")
                return
            _print_intel_preview(intel.staging_dir(env))
            if not _confirmed(
                args,
                "isa run --stage intel --apply",
                "Write the staged saves into the Intelligence Database?",
                "Apply these saves",
                "write rows and cells, relate, then verify",
            ):
                print(
                    f"Cancelled — nothing written; staged files kept in "
                    f"{_rel(intel.staging_dir(env))}."
                )
                return
            version = f"{run_cfg.intel.model}/{env.intel_version}"
            counts = intel.apply(
                env, version=version, accept_possible=_split_ids(args.accept_possible) or set()
            )
            print(
                f"Intel: {counts['created']} row(s) created, {counts['updated']} updated, "
                f"{counts['distributed']} save(s) Distributed, {counts['none']} neither brand "
                f"nor lesson."
            )
            if counts["failed"]:
                print(
                    f"  ⚠ {counts['failed']} save(s) failed and stay Routed — see the log, "
                    f"then re-run: isa run --stage intel --apply"
                )
            print(f"Handoff for Cowork: {_rel(build_handoff(env))}")
            return

        counts = intel.prepare(env, only=_split_ids(args.source_id))
        if counts["staged"] == 0:
            print(
                f"Nothing left to file ({counts['done']} already done, "
                f"{counts['skipped_none']} marked none)."
            )
            return
        result = intel.fill(
            env,
            model=run_cfg.intel.model,
            template=Path("prompts/intel_v1.3.txt").read_text(encoding="utf-8"),
        )
        d = intel.staging_dir(env)
        print(
            f"Staged {counts['staged']} save(s): {result['brand']} brand, {result['lesson']} "
            f"lesson, {result['none']} neither -> {_rel(d)}"
        )
        if result["unanswered"]:
            print(f"  ⚠ {result['unanswered']} save(s) got no reply and stay Routed.")
        if result["none_share"] > 0.05:
            print(
                f"  ⚠ kind=none is {result['none_share']:.0%} — above 5%, stop and decide "
                f"before --apply"
            )
        _print_intel_preview(d)
        print(f"  Full preview {_rel(d / 'preview.json')}, then:\n  isa run --stage intel --apply")
        print("Nothing has been written to the Intelligence Database yet.")
    except TerminalBackendError as exc:
        flush_logs()
        print(f"\n⏹  stopped · {exc}")
        print(
            "   This won't resolve by retrying now (usage limit / auth). "
            "Resume later with: isa run --stage intel"
        )
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc))


def _has_collections() -> bool:
    """True if config/collections.json exists (patchable in tests)."""
    return Path("config/collections.json").exists()


def _nested_progress(label: str):
    """Factory for nested (level=1) StageProgress bars used by the sequencer's per-group stages."""
    from insta_save.helpers.observability import StageProgress, RULE_NESTED
    return StageProgress(label, width=RULE_NESTED, level=1)


def _dispatch_mode(args) -> None:
    """Run the pipeline in first-time or incremental mode (no --stage given)."""
    env = _load_env()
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


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.command == "run":
        if args.stage is None:
            _dispatch_mode(args)
            return
        dispatch_run(args)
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
