"""isa run --stage route / knowledge / meals / research — the tier-2 command handlers."""

import json
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from notion_client import Client

from cli.isa import _confirmed, _guard, _rel
from insta_save.adapters.notion import _get_data_source_id, ensure_schema
from insta_save.backends.base import TerminalBackendError
from insta_save.config.collections import load_collections as _load_collections
from insta_save.config.env import load_env as _load_env
from insta_save.config.run import load_run_config as _load_run
from insta_save.config.tags import load_vocab
from insta_save.destinations.biz_research_log.config import load_intel_config
from insta_save.destinations.recipes.config import load_recipes
from insta_save.destinations.workspace import CONFIG_EXAMPLES, SAMPLE_TOPICS, TIER_TWO_SECTIONS
from insta_save.helpers import tui
from insta_save.helpers.prompts import load_prompt
from insta_save.helpers.observability import StageProgress, setup_logging
from insta_save.routing.config import load_routes
from insta_save.routing.notion import ensure_routing_schema
from insta_save.setup.files import ensure_guard_file
from insta_save.setup.workspace import Section


WORKSPACE_NAMES = tuple(TIER_TWO_SECTIONS)


def _canonical(names: list[str]) -> list[str]:
    if unknown := [name for name in names if name not in TIER_TWO_SECTIONS]:
        raise ValueError(f"unknown destinations: {', '.join(unknown)}")
    return [name for name in WORKSPACE_NAMES if name in names]


def workspace_sections(names: list[str]) -> list[Section]:
    """The tier 2 sections for `isa setup --with`, in the order they appear on the page."""
    return [TIER_TWO_SECTIONS[name] for name in _canonical(names)]


def workspace_examples(names: list[str]) -> list[str]:
    """The example configs the named destinations need, each once."""
    return list(
        dict.fromkeys(example for name in _canonical(names) for example in CONFIG_EXAMPLES[name])
    )


def _topics_database_is_empty(env) -> bool:
    """Samples and the guard file belong to a fresh topics database; a database with pages is
    the user's, and an empty guard file would switch off the protection of their text."""
    client = Client(auth=env.notion_token)
    data_source = _get_data_source_id(client, env.notion_knowledge_database_id)
    return not client.data_sources.query(data_source, page_size=1).get("results")


def finish_workspace(env, names: list[str], config_dir: Path) -> dict:
    """Bring each named destination's databases up to what its stage writes, and seed them.

    Every step skips what is already in place, so a re-run changes nothing. Returns one summary
    per name; a refusal from a setup (a clashing property, an unreadable database) propagates."""
    from insta_save.destinations.biz_research_log import notion as notion_intel
    from insta_save.destinations.knowledge_extract import notion as notion_knowledge
    from insta_save.destinations.recipes import notion as notion_recipes

    ordered = _canonical(names)
    summary: dict[str, dict] = {}
    if not ordered:
        return summary
    ensure_routing_schema(env)
    for name in ordered:
        if name == "knowledge":
            plan = notion_knowledge.plan_setup(env)
            schema = notion_knowledge.setup(env) if any(plan.values()) else None
            summary[name] = {"schema": schema}
            if _topics_database_is_empty(env):
                summary[name]["guard_file"] = ensure_guard_file(Path(env.kb_user_blocks))
                summary[name]["sample_topics"] = notion_knowledge.create_sample_topics(
                    env, SAMPLE_TOPICS
                )
            else:
                summary[name][
                    "note"
                ] = "topics database already has pages — no samples or guard file written"
        elif name == "meals":
            cfg = load_recipes(config_dir / "meals.json")
            plan = notion_recipes.plan_setup(env, cfg)
            schema = notion_recipes.setup(env, cfg) if any(plan.values()) else None
            summary[name] = {"schema": schema}
        else:
            cfg = load_intel_config(config_dir / "research.json")
            plan = notion_intel.plan_intel_schema(env, cfg)
            schema = None
            if any(plan.values()):
                schema = notion_intel.apply_intel_schema(env, plan, Path(env.data_dir) / "idb", cfg)
            summary[name] = {"schema": schema}
            if not cfg.business:
                summary[name]["note"] = "fill business in config/research.json"
    return summary


def _distribute_label(source_id, title) -> str:
    """Display text for an item preview line: the title, or the source_id when there is
    none (never a placeholder)."""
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


def _not_boundary_targets() -> frozenset[str]:
    """Pages owned by the recipe and research-log stages, which boundary routing never judges."""
    from insta_save.destinations.biz_research_log.config import load_intel_config

    def recipes_or_none():
        try:
            return load_recipes()
        except FileNotFoundError:
            return None

    targets = {_guard(load_intel_config).target}
    recipes = _guard(recipes_or_none)
    if recipes is not None:
        targets.add(recipes.target)
    return frozenset(targets)


def _build_route_key(env, collections_cfg) -> list[str]:
    """Build and freeze the route answer key from live Notion; returns the lines to print."""
    from insta_save.adapters.notion import query_by_status
    from insta_save.destinations.shared import DEFAULT_KNOWLEDGE_RELATION, relation_property
    from insta_save.routing import evaluate as route_eval
    from insta_save.routing.notion import query_knowledge_boundaries

    path = Path(env.data_dir) / "route-answer-key.json"
    if path.exists():
        raise SystemExit(f"{path} exists — the answer key is frozen; delete it to rebuild")
    items = query_by_status(env, "Routed") + query_by_status(env, "Distributed")
    pages = query_knowledge_boundaries(env)
    key = route_eval.build_answer_key(
        items,
        pages,
        load_routes(),
        collections_cfg,
        knowledge_relation=relation_property(
            env, env.notion_knowledge_database_id, DEFAULT_KNOWLEDGE_RELATION
        ),
        not_boundary_targets=_not_boundary_targets(),
    )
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


def dispatch_route(args) -> None:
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


def _distribute_setup(args) -> None:
    """`knowledge --add-columns`: add the archive relation, the page action property and the
    Boundary columns Knowledge Extract uses. It leaves the routing schema to the first plain run, so
    every write it makes is one the user confirmed."""
    from insta_save.destinations.knowledge_extract import notion as notion_knowledge

    env = _guard(_load_env)
    if not env.notion_knowledge_database_id:
        raise SystemExit(
            "isa run --stage knowledge --add-columns: NOTION_KNOWLEDGE_DATABASE_ID is not set — "
            "point it at the topic pages database (and share that database with the integration)"
        )
    print(f"Logging to {_rel(setup_logging('distribute'))}")
    try:
        plan = notion_knowledge.plan_setup(env)
        print(f"Setup plan: {plan}")
        if not any(plan.values()):
            print("Nothing to set up — the schema is already in place.")
            return
        if not _confirmed(
            args,
            "isa run --stage knowledge --add-columns",
            "Change the archive and topic pages schemas as planned?",
            "Apply the setup",
            "add the archive relation, the page action property and the Boundary columns",
        ):
            print("Cancelled — nothing written.")
            return
        print(f"Setup done: {notion_knowledge.setup(env)}")
    except RuntimeError as exc:
        raise SystemExit(str(exc))


def dispatch_distribute(args) -> None:
    from insta_save.backends import base
    from insta_save.helpers.observability import flush_logs
    from insta_save.destinations.knowledge_extract import stage as distribute

    # Validate before loading anything — a bad invocation must not touch real config.
    if args.rebuild and args.apply:
        raise SystemExit(
            "isa run --stage knowledge: --rebuild and --apply cannot be combined"
        )
    if args.tables and args.rebuild:
        raise SystemExit(
            "isa run --stage knowledge: --tables and --rebuild cannot be combined"
        )
    if args.add_columns:
        clashing = [
            flag
            for flag, given in (
                ("--target", args.target),
                ("--apply", args.apply),
                ("--rebuild", args.rebuild),
                ("--tables", args.tables),
            )
            if given
        ]
        if clashing:
            raise SystemExit(
                "isa run --stage knowledge: --add-columns cannot be combined with "
                f"{', '.join(clashing)}"
            )
        _distribute_setup(args)
        return
    if not args.target:
        raise SystemExit("isa run --stage knowledge: --target '<page name>' is required")
    env = _guard(_load_env)
    ensure_schema(env)
    ensure_routing_schema(env)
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
                    "isa run --stage knowledge --rebuild: refusing to change Notion "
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
                    f"isa run --stage knowledge --apply: refusing — "
                    f"{len(review.violations)} violation(s) in the proposal; fix "
                    f"{_rel(proposal)} or re-run fill"
                )

            if args.yes:
                proceed = True
            elif not sys.stdin.isatty():
                raise SystemExit(
                    "isa run --stage knowledge --apply: refusing to write without "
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
            template=load_prompt("distribute_v3.0.txt"),
            tables_template=load_prompt("distribute_tables_v1.0.txt"),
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
              f"  isa run --stage knowledge --target {args.target!r} --apply")
        print("Nothing has been written to the page yet.")
        return
    except TerminalBackendError as exc:
        flush_logs()
        print(f"\n⏹  stopped · {exc}")
        print("   This won't resolve by retrying now (usage limit / auth). "
              f"Resume later with: isa run --stage knowledge --target {args.target!r}"
              f"{' --apply' if args.apply else ''}")
        return
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc))


def _recipe_setup(args, env, cfg) -> None:
    """`meals --add-columns`: add the columns and relations the recipe stage writes. It skips the
    routing schema, so every write it makes is one the user confirmed."""
    from insta_save.destinations.recipes import notion as notion_recipes

    print(f"Logging to {_rel(setup_logging('recipe'))}")
    try:
        plan = notion_recipes.plan_setup(env, cfg)
        print(f"Setup plan: {plan}")
        if not any(plan.values()):
            print("Nothing to set up — the schema is already in place.")
            return
        if not _confirmed(
            args,
            "isa run --stage meals --add-columns",
            "Change the recipe database and archive schemas as planned?",
            "Apply the setup",
            "add the missing columns, options and relations",
        ):
            print("Cancelled — nothing written.")
            return
        print(f"Setup done: {notion_recipes.setup(env, cfg)}")
    except RuntimeError as exc:
        raise SystemExit(str(exc))


def dispatch_recipe(args) -> None:
    from insta_save.helpers.observability import flush_logs
    from insta_save.destinations.recipes import stage as recipes

    env = _guard(_load_env)
    if not env.notion_recipe_database_id:
        raise SystemExit(
            "isa run --stage meals: NOTION_RECIPE_DATABASE_ID is not set — point it at the "
            "recipe database"
        )
    if args.add_columns:
        clashing = [
            flag
            for flag, given in (
                ("--target", args.target),
                ("--apply", args.apply),
                ("--rebuild", args.rebuild),
                ("--tables", args.tables),
            )
            if given
        ]
        if clashing:
            raise SystemExit(
                "isa run --stage meals: --add-columns cannot be combined with "
                f"{', '.join(clashing)}"
            )
        _recipe_setup(args, env, _guard(load_recipes))
        return
    ensure_schema(env)
    ensure_routing_schema(env)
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
                    "isa run --stage meals --apply: refusing to write without confirmation "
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
            template=load_prompt("recipe_v1.0.txt"),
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
            f"  isa run --stage meals --apply"
        )
        print("Nothing has been written to Notion yet.")
        return
    except TerminalBackendError as exc:
        flush_logs()
        print(f"\n⏹  stopped · {exc}")
        print(
            "   This won't resolve by retrying now (usage limit / auth). "
            "Resume later with: isa run --stage meals"
        )
        return
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc))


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


def _intel_setup(args, env, intel_cfg) -> None:
    """`research --add-columns`: add the columns, options and relation the stage writes. It skips
    the routing schema, so every write it makes is one the user confirmed."""
    from insta_save.destinations.biz_research_log import notion as notion_intel

    print(f"Logging to {_rel(setup_logging('intel'))}")
    try:
        plan = notion_intel.plan_intel_schema(env, intel_cfg)
        print(f"Schema setup plan: {plan}")
        if not any(plan.values()):
            print("Nothing to set up — the schema is already in place.")
            return
        if not _confirmed(
            args,
            "isa run --stage research --add-columns",
            "Change the Biz Research Log schema as planned?",
            "Apply the setup",
            "rename the title, add the missing columns, options and relation",
        ):
            print("Cancelled — nothing written.")
            return
        result = notion_intel.apply_intel_schema(env, plan, Path(env.data_dir) / "idb", intel_cfg)
        print(f"Schema setup done: {result}")
    except RuntimeError as exc:
        raise SystemExit(str(exc))


def dispatch_intel(args) -> None:
    from insta_save.helpers.observability import flush_logs
    from insta_save.destinations.biz_research_log.config import load_intel_config
    from insta_save.destinations.biz_research_log.handoff import build_handoff
    from insta_save.destinations.biz_research_log import stage as intel

    env = _guard(_load_env)
    if not env.notion_intel_database_id:
        raise SystemExit(
            "isa run --stage research: NOTION_RESEARCH_DATABASE_ID is not set — point it at the "
            "Biz Research Log (and share that database with the integration)"
        )
    intel_cfg = _guard(load_intel_config)
    if args.add_columns:
        clashing = [
            flag
            for flag, given in (
                ("--target", args.target),
                ("--apply", args.apply),
                ("--rebuild", args.rebuild),
                ("--tables", args.tables),
            )
            if given
        ]
        if clashing:
            raise SystemExit(
                "isa run --stage research: --add-columns cannot be combined with "
                f"{', '.join(clashing)}"
            )
        _intel_setup(args, env, intel_cfg)
        return
    ensure_schema(env)
    ensure_routing_schema(env)
    run_cfg = _guard(_load_run)
    log_path = setup_logging("intel")
    print(f"Logging to {_rel(log_path)}")
    try:
        if args.apply:
            if not (intel.staging_dir(env) / "replies.json").exists():
                print("nothing staged — run isa run --stage research first")
                return
            _print_intel_preview(intel.staging_dir(env))
            if not _confirmed(
                args,
                "isa run --stage research --apply",
                "Write the staged saves into the Biz Research Log?",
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
                env,
                version=version,
                accept_possible=_split_ids(args.accept_possible) or set(),
                config=intel_cfg,
            )
            print(
                f"Intel: {counts['created']} row(s) created, {counts['updated']} updated, "
                f"{counts['distributed']} save(s) Distributed, {counts['none']} neither brand "
                f"nor lesson."
            )
            if counts["failed"]:
                print(
                    f"  ⚠ {counts['failed']} save(s) failed and stay Routed — see the log, "
                    f"then re-run: isa run --stage research --apply"
                )
            print(f"Handoff for Cowork: {_rel(build_handoff(env, intel_cfg))}")
            return

        counts = intel.prepare(env, only=_split_ids(args.source_id), config=intel_cfg)
        if counts["staged"] == 0:
            print(
                f"Nothing left to file ({counts['done']} already done, "
                f"{counts['skipped_none']} marked none)."
            )
            return
        result = intel.fill(
            env,
            model=run_cfg.intel.model,
            template=load_prompt("intel_v1.3.txt"),
            config=intel_cfg,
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
        print(
            f"  Full preview {_rel(d / 'preview.json')}, then:\n  isa run --stage research --apply"
        )
        print("Nothing has been written to the Biz Research Log yet.")
    except TerminalBackendError as exc:
        flush_logs()
        print(f"\n⏹  stopped · {exc}")
        print(
            "   This won't resolve by retrying now (usage limit / auth). "
            "Resume later with: isa run --stage research"
        )
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc))
