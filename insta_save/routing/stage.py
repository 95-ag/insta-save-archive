"""Route stage — Tagged -> Routed. route_target is resolved from config/routes.json
(primary topic > tag > collection > group); `--boundary-check` adds a model check whose dry-run
decisions a live run replays. Missing/empty routes.json => routing disabled (every item stays
Tagged). summary/externals untouched."""

import json
import logging
from pathlib import Path

from insta_save.adapters.notion import get_item_status
from insta_save.orchestrator.runner import run_priority_stage
from insta_save.routing.boundary import Decision, check_boundaries
from insta_save.routing.notion import (
    ensure_routing_schema,
    query_knowledge_boundaries,
    write_route,
    write_unroute,
)

log = logging.getLogger(__name__)


def select_route_items(items, collections_cfg, *, group, source_id) -> list[dict]:
    """The items a route run covers. `source_id` wins and ignores `group` (it is the only way
    to reach an item with no collections). `group` matches the group an item is ENRICHED
    under, so a cross-tagged stray does not ride along with every group it touches; an item
    with no extract=yes collection (enrich_group None) falls back to its collections' groups
    so nothing a collection filter used to reach is stranded."""
    if source_id is not None:
        return [it for it in items if it.get("source_id") == source_id]
    if group is None:
        return list(items)

    def _in_group(item):
        collections = item.get("collections", [])
        enriched_under = collections_cfg.enrich_group(collections)
        if enriched_under is not None:
            return enriched_under == group
        return any(collections_cfg.group_of(c) == group for c in collections)

    return [it for it in items if _in_group(it)]


_REPLAY_AGAIN = "run the same command again with --dry-run, read the moves, then run it live"


def _decisions_path(env) -> Path:
    return Path(env.data_dir) / "route-eval" / "boundary-decisions.json"


def _save_decisions(env, scope: dict, decisions: dict) -> None:
    path = _decisions_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "scope": scope,
        "decisions": {
            pid: {"target": d.target, "reason": d.reason, "changed": d.changed}
            for pid, d in decisions.items()
        },
    }
    path.write_text(json.dumps(body, indent=2, ensure_ascii=False), encoding="utf-8")


def _load_decisions(env, scope: dict, chosen: list) -> dict:
    """The decisions the user read in the dry run, for exactly this run's items. Refused
    rather than re-asked: a second model call can answer differently from the list read."""
    path = _decisions_path(env)
    if not path.exists():
        raise RuntimeError(f"boundary check: no dry run to replay ({path}) — {_REPLAY_AGAIN}")
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"boundary check: the saved dry run {path} is not readable ({exc}) — {_REPLAY_AGAIN}"
        ) from exc
    if saved.get("scope") != scope:
        raise RuntimeError(
            f"boundary check: the dry run covered {saved.get('scope')}, this run {scope} "
            f"— {_REPLAY_AGAIN}"
        )
    decided = saved.get("decisions", {})
    missing = [it["page_id"] for it in chosen if it["page_id"] not in decided]
    if missing:
        raise RuntimeError(
            f"boundary check: {len(missing)} item(s) the dry run never decided "
            f"(first {missing[0]}) — {_REPLAY_AGAIN}"
        )
    return {
        pid: Decision(pid, d["target"], d["changed"], d["reason"])
        for pid, d in decided.items()
        if pid in {it["page_id"] for it in chosen}
    }


def _failed_reply_path(env) -> Path:
    path = Path(env.data_dir) / "route-eval" / "failed-reply.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _boundary_decisions(env, items, routes, collections_cfg, run_cfg) -> dict:
    """One boundary check over the run's selected items, before any write. Tags are the
    proposals; the check keeps a proposal its page's boundary accepts and moves the rest."""
    proposals = {
        it["page_id"]: routes.route_for(
            it.get("tags", []),
            it.get("collections", []),
            [collections_cfg.group_of(c) for c in it.get("collections", [])],
            primary_topic=it.get("primary_topic"),
        )
        for it in items
    }
    return check_boundaries(
        items,
        proposals,
        query_knowledge_boundaries(env),
        refuse=set(run_cfg.distribute.refuse_pages),
        model=run_cfg.route.model,
        batch_size=run_cfg.route.batch_size,
        keep=_failed_reply_path(env),
    )


def _selector(env, routes, collections_cfg, run_cfg, *, scope, check, dry_run, decisions):
    """The select_fn handed to the runner: choose the run's items, then (check on) decide all of
    them before the first write. A dry run asks the model and saves its decisions; a live run
    replays that file and never asks, so it writes exactly the move list the user read."""

    def select(items):
        chosen = select_route_items(
            items, collections_cfg, group=scope["group"], source_id=scope["source_id"]
        )
        if check:
            if scope["limit"] is not None:
                chosen = chosen[: scope["limit"]]
            if dry_run:
                # Cleared first, so a dry run that fails leaves no older list to replay.
                _decisions_path(env).unlink(missing_ok=True)
                decided = _boundary_decisions(env, chosen, routes, collections_cfg, run_cfg)
                _save_decisions(env, scope, decided)
            else:
                decided = _load_decisions(env, scope, chosen)
            decisions.update(decided)
        return chosen

    return select


def _scope(*, reroute, group, source_id, limit) -> dict:
    return {"reroute": reroute, "group": group, "source_id": source_id, "limit": limit}


def _finish_replay(env, check, dry_run, counts) -> None:
    """A decision set is applied once: a clean live run deletes it; a failure keeps it, so a
    re-run with the same scope replays it for the items still selected — under `--limit`, a
    re-run that selects an item the dry run never decided is refused instead."""
    if check and not dry_run and not counts.get("failed"):
        _decisions_path(env).unlink(missing_ok=True)


def _record_change(changes, item, decision, from_target) -> None:
    if decision is not None and decision.changed:
        changes.append(
            {
                "title": item.get("title"),
                "source_id": item.get("source_id"),
                "from_target": from_target,
                "to_target": decision.target,
                "reason": decision.reason,
            }
        )


def _decision_source(routes, tags, collections, groups, primary_topic, target) -> str:
    """Classify how an already-resolved `target` (routes.route_for, primary topic
    included) was decided: "primary" only when the item's primary topic actually
    changed the destination from what plain by_tag/collection/group order alone would
    have produced; "order" otherwise — including a primary topic with a rule that
    happens to agree with the order-only answer (review fix round 1)."""
    order_target = routes.route_for(tags, collections, groups)
    return "primary" if target != order_target else "order"


def _route_item(
    env, item, routes, collections_cfg, *, dry_run=False, decided=None, decisions=None, changes=None
) -> str:
    tags, collections = item.get("tags", []), item.get("collections", [])
    groups = [collections_cfg.group_of(c) for c in collections]
    primary_topic = item.get("primary_topic")
    target = routes.route_for(tags, collections, groups, primary_topic=primary_topic)
    decision = (decisions or {}).get(item["page_id"])
    if decision is not None:
        if changes is not None:
            _record_change(changes, item, decision, target)
        target = decision.target
    if target is None:
        return "unrouted"
    if not dry_run:
        write_route(env, item["page_id"], target)
    if decided is not None:
        if decision is not None and decision.changed:
            by = "boundary"
        else:
            by = _decision_source(routes, tags, collections, groups, primary_topic, target)
        decided[by] = decided.get(by, 0) + 1
    return "routed"


def run_route_stage(
    env,
    routes,
    collections_cfg,
    progress,
    *,
    limit=None,
    group=None,
    source_id=None,
    dry_run=False,
    write_delay: float = 0.0,
    run_cfg=None,
    boundary_check=False,
) -> dict:
    """Drive routing over Tagged items. Counters: routed / unrouted / failed, plus
    "decided_by": {"primary": n, "order": n} (plus "boundary": n and "boundary_changes", the
    list of items the boundary check moved, when `boundary_check` is on) — how many of the
    routed items' targets were actually changed by the item's primary topic (differs from the
    order-only answer) versus decided by plain by_tag/collection/group order (review fix round 1;
    same semantics as run_reroute_stage's breakdown).

    dry_run: when True, no Notion writes are made and write_delay is forced to 0
    (there is nothing to throttle when nothing is written)."""
    if not dry_run:
        ensure_routing_schema(env)
    effective_delay = 0.0 if dry_run else write_delay
    decided: dict = {"primary": 0, "order": 0}
    decisions: dict = {}
    changes: list = []
    if boundary_check:
        decided["boundary"] = 0
    counts = run_priority_stage(
        env,
        "Tagged",
        lambda e, it, ctx: _route_item(
            e,
            it,
            routes,
            collections_cfg,
            dry_run=dry_run,
            decided=decided,
            decisions=decisions,
            changes=changes,
        ),
        progress,
        limit=limit,
        select_fn=_selector(
            env,
            routes,
            collections_cfg,
            run_cfg,
            scope=_scope(reroute=False, group=group, source_id=source_id, limit=limit),
            check=boundary_check,
            dry_run=dry_run,
            decisions=decisions,
        ),
        stage_key="route",
        bar_label="Route (Tagged)",
        write_delay=effective_delay,
        delay_on={"routed"},
    )
    counts["decided_by"] = decided
    if boundary_check:
        counts["boundary_changes"] = changes
    _finish_replay(env, boundary_check, dry_run, counts)
    return counts


def _reroute_item(
    env,
    item,
    routes,
    collections_cfg,
    moves: dict,
    *,
    decided=None,
    dry_run=False,
    decisions=None,
    changes=None
) -> str:
    """Re-evaluate one already-Routed item's target against the current routes config.

    `moves` is a shared (old_target, new_target) -> count accumulator the caller collects
    across the run — new_target=None means the item lost its route and went back to Tagged.
    `decided` is the companion "primary"/"order" -> count accumulator: "primary" only when
    the item's primary topic actually changed the NEW target from what plain rule order
    alone would have produced (see _decision_source); "order" otherwise, including a
    primary topic whose rule happens to agree with the order-only answer (review fix
    round 1). Both only ever grow for an item that actually moves, and both are optional
    so the caller can preview a decision without recording it. run_priority_stage's
    process_fn contract only returns a single counter name, so this detail rides along on
    the side channels instead.

    "unchanged" only applies when the recomputed target matches a REAL current target —
    an item stuck in Routed with route_target already None must still be sent back to
    Tagged if it still resolves to no route, or it would stay stuck there forever with
    distribute never seeing it."""
    tags, collections = item.get("tags", []), item.get("collections", [])
    groups = [collections_cfg.group_of(c) for c in collections]
    primary_topic = item.get("primary_topic")
    target = routes.route_for(tags, collections, groups, primary_topic=primary_topic)
    decision = (decisions or {}).get(item["page_id"])
    if decision is not None:
        target = decision.target
    current = item.get("route_target")
    if target == current and current is not None:
        return "unchanged"
    if decision is not None and changes is not None:
        changes.append(
            {
                "title": item.get("title"),
                "source_id": item.get("source_id"),
                "from_target": current,
                "to_target": target,
                "reason": decision.reason,
            }
        )
    if target is None:
        if not dry_run:
            write_unroute(env, item["page_id"])
        moves[(current, None)] = moves.get((current, None), 0) + 1
        return "unrouted"
    if not dry_run:
        write_route(env, item["page_id"], target)
    moves[(current, target)] = moves.get((current, target), 0) + 1
    if decided is not None:
        if decision is not None and decision.target != routes.route_for(
            tags, collections, groups, primary_topic=primary_topic
        ):
            by = "boundary"
        else:
            by = _decision_source(routes, tags, collections, groups, primary_topic, target)
        decided[by] = decided.get(by, 0) + 1
    return "rerouted"


def _reroute_item_guarded(
    env,
    item,
    routes,
    collections_cfg,
    moves: dict,
    *,
    decided=None,
    dry_run=False,
    decisions=None,
    changes=None
) -> str:
    """The per-item function run_reroute_stage actually drives: same decision as
    _reroute_item, plus a stale-read guard around the real write.

    Notion's query index can lag a status change made elsewhere (e.g. a distribute apply
    settling the same item mid-run), so a write must not blindly trust the item list
    run_reroute_stage read at the start of the run. dry-run never writes, so it delegates
    straight through with no extra read. A real run previews the decision first (a
    throwaway moves dict and no `decided` — nothing is recorded, and no read happens, for
    an "unchanged" outcome); when the preview says a write is coming, the item's live
    status is re-read, and the write is skipped — counted "skipped_stale", no move and no
    decision recorded — if the item has already left Routed."""
    if dry_run:
        return _reroute_item(
            env,
            item,
            routes,
            collections_cfg,
            moves,
            decided=decided,
            dry_run=True,
            decisions=decisions,
            changes=changes,
        )
    preview = _reroute_item(
        env, item, routes, collections_cfg, {}, dry_run=True, decisions=decisions
    )
    if preview == "unchanged":
        return "unchanged"
    if get_item_status(env, item["page_id"]) != "Routed":
        return "skipped_stale"
    return _reroute_item(
        env,
        item,
        routes,
        collections_cfg,
        moves,
        decided=decided,
        dry_run=False,
        decisions=decisions,
        changes=changes,
    )


def run_reroute_stage(
    env,
    routes,
    collections_cfg,
    progress,
    *,
    limit=None,
    group=None,
    source_id=None,
    dry_run=False,
    write_delay: float = 0.0,
    run_cfg=None,
    boundary_check=False,
) -> dict:
    """Re-evaluate already-Routed items against routes.json (never Distributed/Misrouted —
    their content already landed on a page; rebuild handles those). Counters: unchanged /
    rerouted / unrouted / skipped_stale / failed, plus "moves": {(old_target, new_target):
    count} with new_target=None for items that lost their route and returned to Tagged, and
    "decided_by": {"primary": n, "order": n} — how many of the rerouted items' NEW targets
    were actually changed by the item's primary topic (differs from the order-only answer)
    versus decided by plain by_tag/collection/group order (review fix round 1).

    dry_run: no Notion writes; write_delay is forced to 0 (nothing to throttle)."""
    if not dry_run:
        ensure_routing_schema(env)
    effective_delay = 0.0 if dry_run else write_delay
    moves: dict = {}
    decided: dict = {"primary": 0, "order": 0}
    decisions: dict = {}
    changes: list = []
    if boundary_check:
        decided["boundary"] = 0
    counts = run_priority_stage(
        env,
        "Routed",
        lambda e, it, ctx: _reroute_item_guarded(
            e,
            it,
            routes,
            collections_cfg,
            moves,
            decided=decided,
            dry_run=dry_run,
            decisions=decisions,
            changes=changes,
        ),
        progress,
        limit=limit,
        select_fn=_selector(
            env,
            routes,
            collections_cfg,
            run_cfg,
            scope=_scope(reroute=True, group=group, source_id=source_id, limit=limit),
            check=boundary_check,
            dry_run=dry_run,
            decisions=decisions,
        ),
        stage_key="reroute",
        bar_label="Reroute (Routed)",
        write_delay=effective_delay,
        delay_on={"rerouted", "unrouted"},
    )
    counts["moves"] = moves
    counts["decided_by"] = decided
    if boundary_check:
        counts["boundary_changes"] = changes
    _finish_replay(env, boundary_check, dry_run, counts)
    return counts
