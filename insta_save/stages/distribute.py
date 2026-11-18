"""Distribute stage — Routed -> Distributed. Files a routed item into its target Knowledge-DB
page behind a review gate.

prepare (read the page as a classified block tree) -> fill (claude-p returns placement ops and a
table pass; Python applies them to the tree in memory, behind the user-block and fact guards) ->
apply (append, verify, trash, then relations and statuses). Attended only: prepare+fill write no
page content (prepare marks already-related items Distributed), apply is a separate invocation."""

import copy
import difflib
import json
import logging
import re
import time
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path

from insta_save import kb_guard, kb_ops, kb_tree
from insta_save.adapters.notion import (
    add_page_action,
    append_children,
    get_blocks_deep,
    get_knowledge_page,
    get_page_boundary,
    query_items_on_page,
    query_routed_for_target,
    remove_knowledge_relation,
    reset_item_to_routed,
    set_knowledge_relation,
    trash_blocks,
    update_rich_text,
    write_distributed,
)
from insta_save.backends import claude_p
from insta_save.backends.base import TerminalBackendError, is_terminal_error
from insta_save.kb_guard import load_user_blocks
from insta_save.kb_tree import build_tree, classify, content_region, tree_from_json, tree_to_json

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Bucket:
    """One pre-grouped slice of a page's items. Buckets are prompt STRUCTURE: a page that
    fits the budget is one call carrying all of them, so the model dedups across them."""

    name: str
    items: list


def _routing_combo(item, routing_tags) -> tuple:
    return tuple(sorted(t for t in item.get("tags", []) if t in routing_tags))


def _content_type(item, content_types):
    return next((t for t in item.get("tags", []) if t in content_types), None)


def _within(items, *, max_items, char_budget) -> bool:
    if max_items is not None and len(items) > max_items:
        return False
    return sum(len(i.get("summary") or "") for i in items) <= char_budget


def _sort_key(item) -> tuple:
    return (item.get("source_id") or "", item.get("page_id") or "")


def _slice_to_budget(items, *, max_items, char_budget) -> list:
    """Greedily slice items (already in final order) into sequential parts each
    satisfying _within. Always makes progress: a single item whose summary alone
    exceeds char_budget still becomes its own part."""
    parts, current = [], []
    for item in items:
        candidate = current + [item]
        if current and not _within(candidate, max_items=max_items, char_budget=char_budget):
            parts.append(current)
            current = [item]
        else:
            current = candidate
    if current:
        parts.append(current)
    return parts


def bucket_items(items, routing_tags, content_types, *, max_items, char_budget) -> list:
    """Partition a page's routed items into prompt buckets. Deterministic, no model:
    bucket order and item order within each bucket are both stable regardless of
    input order.

    Items sharing a routing-tag combo group together; a combo over either bound splits
    by content_type, and any content-type sub-bucket still over bound is sliced into
    sequential parts."""
    partitions = defaultdict(list)
    for item in items:
        partitions[_routing_combo(item, routing_tags)].append(item)

    buckets = []
    for combo in sorted(partitions):
        members = sorted(partitions[combo], key=_sort_key)
        name = " + ".join(combo) if combo else "untagged"
        if _within(members, max_items=max_items, char_budget=char_budget):
            buckets.append(Bucket(name, members))
            continue
        by_type = defaultdict(list)
        for item in members:
            by_type[_content_type(item, content_types) or "untyped"].append(item)
        for ctype in sorted(by_type):
            sub_members = by_type[ctype]
            sub_name = f"{name} · {ctype}"
            if _within(sub_members, max_items=max_items, char_budget=char_budget):
                buckets.append(Bucket(sub_name, sub_members))
                continue
            parts = _slice_to_budget(sub_members, max_items=max_items, char_budget=char_budget)
            for index, part in enumerate(parts, start=1):
                buckets.append(Bucket(f"{sub_name} · part {index}", part))
    return buckets


def chunk_buckets(buckets, *, max_items, char_budget) -> list:
    """Pack buckets into fill calls under the budget. One chunk = one call. A page that
    fits is a single call; an over-budget page chains, each call seeing the merged body
    the previous one produced."""
    chunks, current = [], []
    for bucket in buckets:
        candidate = current + [bucket]
        flat = [i for b in candidate for i in b.items]
        if current and not _within(flat, max_items=max_items, char_budget=char_budget):
            chunks.append(current)
            current = [bucket]
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


_QUICK_ACCESS_MARKER = "Quick Access"
_HEADING_TYPES = {"heading_1", "heading_2", "heading_3"}

_STAGED_FILES = (
    "batch.json",
    "current.json",
    "review.txt",
    "current.md",
    "prompt.txt",
    "proposed.md",
    "proposal.json",
    "diff.txt",
    "rebuild-links.json",
    "failed-reply.txt",
)


def _slug(name) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-") or "page"


def staging_dir(env, target) -> Path:
    d = Path(env.tmp_dir) / "distribute" / _slug(target)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _clear_staging(env, target) -> None:
    """Remove any staged files left from a previous cycle. apply's only freshness check
    compares the live page to current.md, which can't detect a stale batch/proposal pair
    from before new items were routed — so every prepare invalidates the prior cycle."""
    d = staging_dir(env, target)
    for name in _STAGED_FILES:
        (d / name).unlink(missing_ok=True)


_FILL_ATTEMPTS = 3  # 1 initial + 2 retries for a transient or malformed reply
_RETRY_BACKOFF_S = 2.0
_SLOT = re.compile(r"\{(page_name|boundary|numbering|page|items|widen_tables)\}")


def _fill_template(template, values) -> str:
    """Substitute the prompt's slots in one pass. Sequential `str.replace` would re-scan text the
    page itself supplied, and the templates hold literal JSON braces, so `str.format` is out."""
    return _SLOT.sub(lambda match: values[match.group(1)], template)


def _page_lines(nodes, depth, out) -> None:
    for node in nodes:
        mark = f"[{node.id}]" if node.id else "[new]"
        if node.type not in kb_ops._TEXT_TYPES and node.type != "table":
            mark += " (no merge)"
        if node.provenance == "user":
            mark += " (yours)"
        indent = "  " * depth
        if node.type == "table":
            out.append(f"{indent}{mark} [table]")
            for row in node.children:
                row_mark = f"[{row.id}]" if row.id else "[new]"
                row_mark += " (no merge)"
                if row.provenance == "user":
                    row_mark += " (yours)"
                out.append(f"{indent}  {row_mark} {kb_tree._render_cells(row)}")
            continue
        out.append(f"{indent}{mark} {kb_tree.render([replace(node, children=[])])}")
        _page_lines(node.children, depth + 1, out)


def _page_for_prompt(nodes) -> str:
    if not nodes:
        return "(empty — this page has no content yet)"
    lines: list = []
    _page_lines(nodes, 0, lines)
    return "\n".join(lines)


def _tree_numbering_hint(nodes) -> str:
    """Mirror the page's own heading convention. Some pages number their headings (`1 Foundations`,
    `2.3 …`) and some do not; a mismatch reads as a different author. On a numbered page, name the
    NEXT number: a new section has no neighbour to copy from."""
    numbers = []
    for node in nodes:
        if node.type == "heading_1":
            text = kb_tree.plain_text(node).strip()
            leading = text.split()[0].split(".")[0] if text else ""
            if leading.isdigit():
                numbers.append(int(leading))
    if not numbers:
        return "this page does not number its headings — do not add numbers"
    return (
        f"this page numbers its headings — mirror the same scheme; "
        f"the next top-level number is {max(numbers) + 1}"
    )


def _fill_call(prompt, model, *, call, sleep, label, check, keep=None):
    """One model call, parsed and validated by `check`. Retries transient failures AND a reply
    that is malformed or breaks a guard (claude-p is non-deterministic and usually succeeds on
    retry). A terminal error — auth expiry, usage limit — raises immediately. `keep` is a path
    that receives the latest reply that failed, so a refusal can be diagnosed afterwards."""
    last = None
    for attempt in range(1, _FILL_ATTEMPTS + 1):
        reply = None
        try:
            reply = call(prompt, model)
            return check(reply)
        except Exception as exc:  # noqa: BLE001 — classify, then retry or stop
            if keep is not None and reply is not None:
                keep.write_text(reply, encoding="utf-8")
            if is_terminal_error(exc):
                raise TerminalBackendError(
                    f"claude-p hit a terminal error during distribute ({label}): {exc}"
                ) from exc
            last = exc
            log.warning(
                "distribute.fill: attempt %d/%d failed for %s — %s",
                attempt,
                _FILL_ATTEMPTS,
                label,
                exc,
            )
            if attempt < _FILL_ATTEMPTS:
                sleep(_RETRY_BACKOFF_S * attempt)
    raise RuntimeError(f"distribute.fill: {label} failed after {_FILL_ATTEMPTS} attempts: {last}")


def prepare(
    env,
    *,
    target,
    routes,
    vocab,
    budgets,
    version,
    refuse_pages=(),
    stage_empty=False,
) -> int:
    """Stage one target page for fill. Writes nothing to the page.

    Reconciles items already related to the page (proven folded in -> Distributed, no model
    call), then stages the rest with the page read as a classified block tree. Returns the
    number of items staged; 0 means nothing left. `stage_empty` stages the page even then, for
    a table-only pass."""
    if target in refuse_pages:
        raise RuntimeError(
            f"distribute: {target!r} holds only your own material and is listed in "
            "distribute.refuse_pages — nothing is filed into it"
        )
    page_id = get_knowledge_page(env, target)
    _clear_staging(env, target)
    items = query_routed_for_target(env, target)

    already = [i for i in items if page_id in i.get("knowledge_base", [])]
    for item in already:
        write_distributed(env, item["page_id"], version)
    if already:
        log.info(
            "distribute.prepare: reconciled %d already-related items on %s", len(already), target
        )

    pending = [i for i in items if page_id not in i.get("knowledge_base", [])]
    if not pending and not stage_empty:
        log.info("distribute.prepare: nothing pending for %s", target)
        return 0

    # An item belongs to the page once it is related to it or already Distributed: its link on
    # the page then marks a block as ISA's. A merely Routed item's link on a user's block does not.
    on_page = [
        i
        for i in query_items_on_page(env, target, page_id)
        if page_id in i.get("knowledge_base", []) or i.get("status") == "Distributed"
    ]
    region = content_region(build_tree(get_blocks_deep(env, page_id)))
    classify(
        region,
        page_item_links={i["ig_link"] for i in on_page if i.get("ig_link")},
        user_blocks=load_user_blocks(env.kb_user_blocks, target),
    )
    d = staging_dir(env, target)
    (d / "batch.json").write_text(
        json.dumps(
            {
                "target": target,
                "page_id": page_id,
                "boundary": get_page_boundary(env, page_id),
                "items": pending,
                "page_items": on_page,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (d / "current.json").write_text(
        json.dumps({"region": tree_to_json(region)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    log.info("distribute.prepare: staged %d items for %s", len(pending), target)
    return len(pending)


def _unified(current_text, proposed_text) -> str:
    lines = list(
        difflib.unified_diff(
            current_text.splitlines(),
            proposed_text.splitlines(),
            fromfile="current",
            tofile="proposed",
            lineterm="",
        )
    )
    return "\n".join(lines) if lines else "no changes proposed"


def _routing_tags_for(routes, target) -> set:
    """Tags whose routes.json target is this page — the bucketing axis. Derived from the
    live routing config, so there is no second place to keep in sync."""
    return {tag for tag, page in routes.by_tag if page == target}


def fill(
    env,
    *,
    target,
    routes,
    vocab,
    budgets,
    model,
    template,
    tables_template,
    widen_tables=(),
    tables_only=False,
    call=None,
    sleep=time.sleep,
) -> dict:
    """Place the staged items on the page as ops, then run the table pass, and stage the result
    for review. Writes nothing to Notion.

    Returns {"calls", "placed", "skipped", "tables", "failed_chunks"}."""
    call = call or claude_p.consolidate
    d = staging_dir(env, target)
    batch = json.loads((d / "batch.json").read_text(encoding="utf-8"))
    current = tree_from_json(json.loads((d / "current.json").read_text(encoding="utf-8"))["region"])
    pending = {i["source_id"]: i for i in batch["items"]}
    items = {i["source_id"]: i for i in batch.get("page_items", [])} | pending
    widen = frozenset(widen_tables)

    chunks = []
    if not tables_only:
        buckets = bucket_items(
            batch["items"],
            _routing_tags_for(routes, target),
            vocab.content_types,
            max_items=budgets.max_items,
            char_budget=budgets.char_budget,
        )
        chunks = chunk_buckets(
            buckets, max_items=budgets.max_items, char_budget=budgets.char_budget
        )

    running, ops, skipped, prompts = current, [], [], []
    chunks_done = failed_chunks = 0
    for index, chunk in enumerate(chunks, start=1):
        label = f"{target} call {index}/{len(chunks)}"
        chunk_ids = {i["source_id"] for b in chunk for i in b.items if i.get("source_id")}
        prompt = _fill_template(
            template,
            {
                "page_name": target,
                "boundary": batch.get("boundary") or "no boundary recorded",
                "numbering": _tree_numbering_hint(running),
                "page": _page_for_prompt(running),
                "items": _render_buckets(chunk),
            },
        )
        prompts.append(prompt)

        def check(text, running=running, chunk_ids=chunk_ids):
            new_ops, new_skipped = kb_ops.parse_placement(
                text, tree=running, item_ids=chunk_ids, widen_tables=widen
            )
            after = kb_ops.apply_placement(running, new_ops, items)
            problems = kb_ops.ops_violations(current, after, widen_tables=widen, items=items)
            if problems:
                raise ValueError("distribute reply: " + "; ".join(problems))
            return new_ops, new_skipped, after

        try:
            new_ops, new_skipped, running = _fill_call(
                prompt,
                model,
                call=call,
                sleep=sleep,
                label=label,
                check=check,
                keep=d / "failed-reply.txt",
            )
        except RuntimeError as exc:
            # A chunk that exhausts its retries must not discard the chunks that succeeded: its
            # items appear in no op, so apply leaves them Routed for a later run. With nothing
            # staged yet there is no partial result worth keeping, so the first chunk fails loudly.
            if not chunks_done:
                raise
            failed_chunks += 1
            log.warning(
                "distribute.fill: %s — keeping the %d chunk(s) that succeeded; its items stay "
                "Routed for a later run: %s",
                label,
                chunks_done,
                exc,
            )
            continue
        chunks_done += 1
        ops += new_ops
        skipped += new_skipped

    tables = {"tables": [], "widen": []}
    calls = len(chunks)
    if chunks_done or tables_only or not chunks:
        calls += 1
        prompt = _fill_template(
            tables_template,
            {
                "page_name": target,
                "page": _page_for_prompt(running),
                "widen_tables": "\n".join(f"- {t}" for t in sorted(widen)) or "(none)",
            },
        )
        prompts.append(prompt)

        def check_tables(text, running=running):
            parsed = kb_ops.parse_tables(text, tree=running, widen_tables=widen)
            after = kb_ops.apply_tables(running, parsed, items)
            problems = kb_ops.ops_violations(current, after, widen_tables=widen, items=items)
            if problems:
                raise ValueError("distribute table reply: " + "; ".join(problems))
            return parsed, after

        try:
            tables, running = _fill_call(
                prompt,
                model,
                call=call,
                sleep=sleep,
                label=f"{target} table pass",
                check=check_tables,
                keep=d / "failed-reply.txt",
            )
        except RuntimeError as exc:
            if tables_only or not chunks_done:
                raise
            failed_chunks += 1
            log.warning("distribute.fill: table pass failed, keeping the placements: %s", exc)

    (d / "prompt.txt").write_text("\n\n=== NEXT CALL ===\n\n".join(prompts), encoding="utf-8")
    (d / "proposal.json").write_text(
        json.dumps(
            {"ops": ops, "skipped": skipped, "tables": tables}, ensure_ascii=False, indent=2
        ),
        encoding="utf-8",
    )
    (d / "review.txt").write_text(kb_tree.render(running), encoding="utf-8")
    (d / "diff.txt").write_text(
        _unified(kb_tree.render(current), kb_tree.render(running)), encoding="utf-8"
    )
    return {
        "calls": calls,
        "placed": len(ops),
        "skipped": len(skipped),
        "tables": len(tables["tables"]) + len(tables["widen"]),
        "failed_chunks": failed_chunks,
    }


def _render_buckets(buckets) -> str:
    lines = []
    for bucket in buckets:
        lines.append(f"### BUCKET: {bucket.name}")
        for item in bucket.items:
            title = item.get("title")
            ig_link = item.get("ig_link")
            summary = item.get("summary")
            head = f"- [{item.get('source_id')}]"
            if title is not None:
                head += f" «{title}»"
            if ig_link is not None:
                head += f" (url={ig_link})"
            lines.append(head)
            if summary is not None:
                lines.append(f"  summary: {summary}")
        lines.append("")
    return "\n".join(lines)


# Fallback note for an item the model reports as skipped without giving a reason — it
# restates what 'skipped' means, and never invents a specific one (data-integrity.md).
_SKIP_NOTE = "no new information — already covered on the page"


@dataclass(frozen=True)
class _Staged:
    """The staged prepare+fill output for one target, as read from disk."""

    dir: Path
    batch: dict
    proposal: dict
    current: list  # the page's content region as prepare classified it
    proposed: list  # `current` with the staged ops and tables applied
    items: dict  # source_id -> item row, the page's items and the pending ones
    widen: frozenset  # ids of user tables the proposal widens


def _load_staged(env, target) -> _Staged:
    """Read the staged files for `target`, raising apply's own errors when nothing is staged
    or fill hasn't run yet. Shared by `apply` and `preview` so a preview can never describe a
    different run than apply performs: both rebuild the proposed tree the same way."""
    d = staging_dir(env, target)
    if not (d / "batch.json").exists():
        raise RuntimeError(f"distribute.apply: nothing staged for {target!r} — run prepare first")
    if any(not (d / name).exists() for name in ("current.json", "proposal.json")):
        raise RuntimeError(
            f"distribute.apply: {target!r} is prepared but not filled — "
            "run the stage without --apply first"
        )
    batch = json.loads((d / "batch.json").read_text(encoding="utf-8"))
    proposal = json.loads((d / "proposal.json").read_text(encoding="utf-8"))
    current = tree_from_json(json.loads((d / "current.json").read_text(encoding="utf-8"))["region"])
    items = {i["source_id"]: i for i in batch.get("page_items", [])}
    items |= {i["source_id"]: i for i in batch["items"]}
    placed = kb_ops.apply_placement(current, proposal["ops"], items)
    return _Staged(
        dir=d,
        batch=batch,
        proposal=proposal,
        current=current,
        proposed=kb_ops.apply_tables(placed, proposal["tables"], items),
        items=items,
        widen=frozenset(w["table"] for w in proposal["tables"]["widen"]),
    )


@dataclass(frozen=True)
class ApplyPreview:
    """Read-only summary of what `apply` would do for a target, built from staged files alone —
    makes no Notion calls. `title` is None when the source item has none (data-integrity.md);
    the CLI falls back to the source_id for display. `placed` carries `(source_id, title, op)`,
    `skipped` `(source_id, title, reason)`, `unplaced` `(source_id, title)`."""

    placed: list
    skipped: list
    unplaced: list
    tables: int
    diff_text: str
    violations: list


def preview(env, *, target) -> ApplyPreview:
    """What `apply` would do for `target`, read from staged files only — no Notion calls."""
    staged = _load_staged(env, target)
    items, proposal = staged.items, staged.proposal
    placed = [
        (op["item"], items[op["item"]].get("title"), op["op"])
        for op in proposal["ops"]
        if "item" in op
    ]
    skipped = [(s["id"], items[s["id"]].get("title"), s.get("reason")) for s in proposal["skipped"]]
    accounted = {sid for sid, _, _ in placed} | {sid for sid, _, _ in skipped}
    unplaced = [
        (item["source_id"], item.get("title"))
        for item in staged.batch["items"]
        if item["source_id"] not in accounted
    ]
    return ApplyPreview(
        placed=[p for p in placed if p[0]],
        skipped=skipped,
        unplaced=unplaced,
        tables=len(proposal["tables"]["tables"]) + len(proposal["tables"]["widen"]),
        diff_text=_unified(kb_tree.render(staged.current), kb_tree.render(staged.proposed)),
        violations=kb_ops.ops_violations(
            staged.current, staged.proposed, widen_tables=staged.widen, items=staged.items
        ),
    )


def _top_level_removals(current, proposed) -> list:
    """Ids of the blocks the proposal removes, not counting those that go with a removed parent."""
    before, after = kb_guard._index(current), kb_guard._index(proposed)
    gone = set(before) - set(after)
    return [i for i in before if i in gone and before[i][1] not in gone]


def _without(nodes, ids) -> list:
    return [
        replace(node, children=_without(node.children, ids)) for node in nodes if node.id not in ids
    ]


def _first_difference(left, right, path="page") -> str | None:
    """Where two normalised trees first differ, as indices and block types — never text."""
    for index, (a, b) in enumerate(zip(left, right)):
        here = f"{path}[{index}]"
        if a[0] != b[0]:
            return f"{here} type {a[0]} vs {b[0]}"
        if a[1] != b[1]:
            return f"{here} ({a[0]}) text or links"
        found = _first_difference(a[2], b[2], f"{here}.{a[0]}")
        if found:
            return found
    if len(left) != len(right):
        return f"{path} holds {len(left)} block(s), expected {len(right)}"
    return None


def _append_new(env, parent_id, siblings) -> None:
    """Append each run of new blocks under `parent_id` right after the sibling that precedes it
    in the proposal, recording the ids Notion returns so a later run can anchor on them."""
    previous_id, index = None, 0
    while index < len(siblings):
        node = siblings[index]
        if node.id is not None:
            _append_new(env, node.id, node.children)
            previous_id, index = node.id, index + 1
            continue
        run = []
        while index < len(siblings) and siblings[index].id is None:
            run.append(siblings[index])
            index += 1
        if previous_id is None and index < len(siblings):
            raise RuntimeError("distribute.apply: a block would have to go before the first one")
        new_ids = append_children(
            env, parent_id, [kb_ops.write_block(n) for n in run], after=previous_id
        )
        for new_node, new_id in zip(run, new_ids):
            new_node.id = new_id
        previous_id = new_ids[-1]


def _update_merged(env, current, proposed) -> None:
    """Rewrite the rich text of every existing block a merge extended."""
    before = kb_guard._index(current)
    for node in kb_guard._walk(proposed):
        if node.id in before and kb_tree._merged_text(node.rich_text) != kb_tree._merged_text(
            before[node.id][0].rich_text
        ):
            update_rich_text(env, node.id, node.type, kb_ops.write_spans(node.rich_text))


def _page_link_keys(nodes) -> set:
    return {key for node in kb_guard._walk(nodes) for key in kb_tree._own_link_keys(node)}


def _write_items(env, page_id, staged, live_nodes, version) -> dict:
    """Item state — ONLY after the page write is verified. The relation goes first so an
    interruption can never leave an item Distributed without its provenance link.

    A relation makes every future prepare skip the item, so a placed item is linked only when
    its link is on the live page; otherwise it stays Routed for the next cycle."""
    on_page = _page_link_keys(live_nodes)
    placed_ids = {op["item"] for op in staged.proposal["ops"] if "item" in op}
    skipped = {s["id"]: s.get("reason") for s in staged.proposal["skipped"]}
    counts = {"placed": 0, "skipped": 0, "unverified": 0, "unaccounted": 0}
    for item in staged.batch["items"]:
        sid = item["source_id"]
        if sid in placed_ids:
            if kb_tree.link_key(item.get("ig_link") or "") in on_page:
                set_knowledge_relation(env, item["page_id"], page_id)
                write_distributed(env, item["page_id"], version)
                counts["placed"] += 1
            else:
                log.warning("distribute.apply: placed %s but its link is not on the page", sid)
                counts["unverified"] += 1
        elif sid in skipped:
            write_distributed(env, item["page_id"], version, notes=skipped[sid] or _SKIP_NOTE)
            counts["skipped"] += 1
        else:
            log.warning("distribute.apply: %s is in no op — left Routed for the next run", sid)
            counts["unaccounted"] += 1
    return counts


def _live_region(env, page_id) -> list:
    return content_region(build_tree(get_blocks_deep(env, page_id)))


def _unused_template_anchor(region):
    """Id of the template's empty content-anchor heading when the filled page leads with its own
    level-1 heading, so nothing hangs under the anchor. Rebuild keeps it: a rebuilt page may have
    no heading of its own left."""
    if len(region) < 2:
        return None
    first, second = region[0], region[1]
    if (
        first.type == "heading_1"
        and not kb_tree.plain_text(first).strip()
        and not first.children
        and second.type == "heading_1"
    ):
        return first.id
    return None


def apply(env, *, target, version) -> dict:
    """Write the reviewed proposal to the page, then the item state.

    Order: append the new blocks, re-read and verify the page equals the proposal, trash the
    blocks the proposal replaces, then write items. A mismatch stops before any trash. A page
    edited since prepare is refused; one that already carries the proposal (a run that failed
    after its appends) resumes at the trash.

    Returns {"placed", "skipped", "unverified", "unaccounted", "inbox_added"}."""
    staged = _load_staged(env, target)
    problems = kb_ops.ops_violations(
        staged.current, staged.proposed, widen_tables=staged.widen, items=staged.items
    )
    if problems:
        raise RuntimeError(
            "distribute.apply: the staged proposal breaks a guard — " + "; ".join(problems)
        )

    page_id = staged.batch["page_id"]
    removals = _top_level_removals(staged.current, staged.proposed)
    expected = kb_tree.normalise(staged.proposed)
    live = _live_region(env, page_id)
    if kb_tree.normalise(live) == kb_tree.normalise(staged.current):
        writable = copy.deepcopy(staged.proposed)
        _append_new(env, page_id, writable)
        _update_merged(env, staged.current, writable)
        live = _live_region(env, page_id)
        differs = _first_difference(kb_tree.normalise(_without(live, set(removals))), expected)
        if differs:
            raise RuntimeError(
                f"distribute.apply: verify failed, the page differs from the proposal at "
                f"{differs} — nothing was trashed"
            )
    elif kb_tree.normalise(_without(live, set(removals))) == expected:
        log.info(
            "distribute.apply: %s already carries the proposal — resuming at the trash", target
        )
    else:
        raise RuntimeError(
            f"distribute.apply: {target!r} changed since prepare — re-run prepare to restage"
        )

    unused_anchor = _unused_template_anchor(live)
    gone = set(removals) | ({unused_anchor} if unused_anchor else set())
    present = set(kb_guard._index(live))
    still_there = [i for i in removals if i in present] + (
        [unused_anchor] if unused_anchor in present else []
    )
    if still_there:
        trash_blocks(env, still_there)
    counts = _write_items(env, page_id, staged, _without(live, gone), version)
    counts["inbox_added"] = bool(counts["placed"]) and add_page_action(env, page_id, "inbox")
    for name in _STAGED_FILES:
        (staged.dir / name).unlink(missing_ok=True)
    log.info("distribute.apply: %s — %s", target, counts)
    return counts


@dataclass(frozen=True)
class RebuildPreview:
    """Read-only summary of what `rebuild` would do for a target. `isa_blocks` counts the
    top-level ISA blocks that go (their children go with them); `merged_tails` the user blocks
    ISA merged onto, cut back to the user's own prefix; `headings_emptied` the user headings
    left empty only by this removal; `user_blocks_kept` the user's blocks that stay. `items`
    carries `(source_id, title, status)` for every item in scope; `unrecorded_merged` the ids
    of user blocks that carry an item's link with no recorded prefix — they and their items are
    left as they are."""

    isa_blocks: int
    merged_tails: int
    headings_emptied: list
    user_blocks_kept: int
    items: list
    unrecorded_merged: list


@dataclass(frozen=True)
class _RebuildPlan:
    isa_roots: list  # ISA nodes not nested in another ISA node
    tails: list  # (node, spans cut to the user's prefix)
    headings: list  # user headings this removal leaves empty
    kept: int
    unrecorded: list  # user nodes carrying an item link with no recorded prefix
    unrecorded_keys: set


def _user_nodes(nodes):
    """Every node outside ISA's subtrees, depth first."""
    for node in nodes:
        if node.provenance != "isa":
            yield node
            yield from _user_nodes(node.children)


def _isa_roots(nodes):
    for node in nodes:
        if node.provenance == "isa":
            yield node
        else:
            yield from _isa_roots(node.children)


def _sibling_lists(nodes):
    yield nodes
    for node in nodes:
        yield from _sibling_lists(node.children)


def _prefix_spans(spans, chars) -> list:
    """The spans covering the first `chars` characters of their text, the last one cut."""
    kept, used = [], 0
    for span in spans:
        text = kb_tree._span_text(span)
        room = chars - used
        if room <= 0:
            break
        if len(text) > room:
            span = copy.deepcopy(span)
            if "plain_text" in span:
                span["plain_text"] = text[:room]
            if "text" in span:
                span["text"]["content"] = text[:room]
            kept.append(span)
            break
        kept.append(span)
        used += len(text)
    return kept


def _rebuild_plan(region, page_link_keys) -> _RebuildPlan:
    """What a rebuild removes and keeps, and proof the user's blocks survive it. Raises before
    any write when the region holds the Quick Access section or the removal would touch a user
    block the guard protects."""
    for node in kb_guard._walk(region):
        if node.type in _HEADING_TYPES and _QUICK_ACCESS_MARKER in kb_tree.plain_text(node):
            raise RuntimeError(
                f"distribute.rebuild: block {node.id} is the Quick Access section inside the "
                "content region — edit it in Notion first"
            )
    roots = list(_isa_roots(region))
    gone = {n.id for root in roots for n in kb_guard._walk([root])}
    remaining = {n.id for n in kb_guard._walk(region)} - gone
    tails = [
        (n, _prefix_spans(n.rich_text, n.user_prefix))
        for n in _user_nodes(region)
        if n.user_prefix is not None and len(kb_tree.plain_text(n)) > n.user_prefix
    ]
    # region[0] is the template's content anchor: appends hang off it, so it is never removed.
    headings = [
        n
        for siblings in _sibling_lists(region)
        for n in siblings
        if n.type in _HEADING_TYPES
        and n is not region[0]
        and n.provenance != "isa"
        and not any(c.provenance == "user" for c in kb_guard._walk(n.children))
        and kb_guard._emptied_by_isa_removal(n, siblings, remaining)
    ]
    unrecorded = [
        n
        for n in _user_nodes(region)
        if n.user_prefix is None and kb_tree._own_link_keys(n) & page_link_keys
    ]
    predicted = _without(region, gone | {h.id for h in headings})
    cut = {n.id: spans for n, spans in tails}
    for node in kb_guard._walk(predicted):
        if node.id in cut:
            node.rich_text = cut[node.id]
    problems = kb_guard.user_block_violations(region, predicted, widen_tables=set())
    if problems:
        raise RuntimeError(
            "distribute.rebuild: it would touch the user's text — " + "; ".join(problems)
        )
    return _RebuildPlan(
        isa_roots=roots,
        tails=tails,
        headings=headings,
        kept=sum(1 for n in kb_guard._walk(predicted) if n.provenance == "user"),
        unrecorded=unrecorded,
        unrecorded_keys={k for n in unrecorded for k in kb_tree._own_link_keys(n)},
    )


def _page_items(rows, page_id) -> list:
    """Items whose link marks a block as ISA's: related to the page, or already Distributed
    onto it. A merely Routed item's link in a user's block does not."""
    return [
        r
        for r in rows
        if page_id in r.get("knowledge_base", []) or r.get("status") == "Distributed"
    ]


def _link_keys(urls) -> set:
    return {k for k in (kb_tree.link_key(u or "") for u in urls) if k}


def _remembered_links(env, target) -> set:
    """Links of the items a rebuild already reset: once their relations are gone nothing on
    Notion's side marks their entries as ISA's, so an interrupted rebuild writes them down
    before the first reset and a re-run classifies from them too."""
    path = staging_dir(env, target) / "rebuild-links.json"
    return set(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else set()


def _classified_region(env, target, page_id, urls) -> list:
    region = content_region(build_tree(get_blocks_deep(env, page_id)))
    classify(
        region, page_item_links=set(urls), user_blocks=load_user_blocks(env.kb_user_blocks, target)
    )
    return region


def _plan_rebuild(env, target):
    page_id = get_knowledge_page(env, target)
    rows = query_items_on_page(env, target, page_id)
    urls = {r["ig_link"] for r in _page_items(rows, page_id) if r.get("ig_link")}
    urls |= _remembered_links(env, target)
    region = _classified_region(env, target, page_id, urls)
    return page_id, rows, urls, region, _rebuild_plan(region, _link_keys(urls))


def rebuild_preview(env, *, target) -> RebuildPreview:
    """What `rebuild` would do for `target`. Notion reads only — never writes."""
    _, rows, _, _, plan = _plan_rebuild(env, target)
    return RebuildPreview(
        isa_blocks=len(plan.isa_roots),
        merged_tails=len(plan.tails),
        headings_emptied=[kb_tree.plain_text(h) for h in plan.headings],
        user_blocks_kept=plan.kept,
        items=[(r["source_id"], r.get("title"), r.get("status")) for r in rows],
        unrecorded_merged=[n.id for n in plan.unrecorded],
    )


def rebuild(env, *, target) -> dict:
    """Take ISA's entries off `target` and put its items back to Routed, keeping every block
    that is the user's. Trashed blocks are restorable from Notion's trash.

    Refuses before any write when the removal would touch a user block or the region holds the
    Quick Access section. Items go FIRST, page second: a failure among the items leaves the
    page untouched and a re-run picks up the rest, whereas a page cleared before its items would
    leave relations pointing at removed content. An item whose link sits in a user block with no
    recorded prefix is left related and Distributed — that block stays, so its entry is still
    there. The page is then re-read and re-planned, and refused if it changed meanwhile. A
    Distributed or Misrouted item is reset to Routed (`route_target` untouched); any other
    status loses only its relation.

    Re-running is safe: with nothing left to remove it writes nothing.
    Returns {"items_reset", "relations_removed", "isa_blocks_trashed", "tails_stripped",
    "headings_trashed", "kept_distributed"}."""
    page_id, rows, urls, region, plan = _plan_rebuild(env, target)
    (staging_dir(env, target) / "rebuild-links.json").write_text(
        json.dumps(sorted(urls)), encoding="utf-8"
    )
    counts = {
        "items_reset": 0,
        "relations_removed": 0,
        "isa_blocks_trashed": 0,
        "tails_stripped": 0,
        "headings_trashed": 0,
        "kept_distributed": 0,
    }
    for row in rows:
        if kb_tree.link_key(row.get("ig_link") or "") in plan.unrecorded_keys:
            counts["kept_distributed"] += 1
            continue
        if remove_knowledge_relation(env, row["page_id"], page_id):
            counts["relations_removed"] += 1
        if row.get("status") in ("Distributed", "Misrouted"):
            reset_item_to_routed(env, row["page_id"])
            counts["items_reset"] += 1

    fresh = _classified_region(env, target, page_id, urls)
    if kb_tree.normalise(fresh) != kb_tree.normalise(region):
        raise RuntimeError(
            f"distribute.rebuild: {target!r} changed during rebuild — items were already reset "
            "and nothing on the page was touched; re-running rebuild is safe"
        )
    plan = _rebuild_plan(fresh, _link_keys(urls))
    for node, spans in plan.tails:
        update_rich_text(env, node.id, node.type, kb_ops.write_spans(spans))
    doomed = [n.id for n in plan.isa_roots] + [h.id for h in plan.headings]
    if doomed:
        trash_blocks(env, doomed)
    counts["isa_blocks_trashed"] = len(plan.isa_roots)
    counts["tails_stripped"] = len(plan.tails)
    counts["headings_trashed"] = len(plan.headings)
    _clear_staging(env, target)
    log.info("distribute.rebuild: %s — %s", target, counts)
    return counts
