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
    get_page_blocks,
    get_page_boundary,
    query_items_for_rebuild,
    query_items_on_page,
    query_routed_for_target,
    remove_knowledge_relation,
    replace_section_blocks,
    reset_item_to_tagged,
    set_heading_text,
    set_knowledge_relation,
    trash_blocks,
    update_rich_text,
    write_distributed,
)
from insta_save.backends import claude_p
from insta_save.backends.base import TerminalBackendError, is_terminal_error
from insta_save.kb_guard import load_user_blocks
from insta_save.kb_tree import build_tree, classify, content_region, tree_from_json, tree_to_json
from insta_save.markdown_blocks import blocks_to_markdown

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

_STAGED_FILES = (
    "batch.json",
    "current.json",
    "review.txt",
    "current.md",
    "prompt.txt",
    "proposed.md",
    "proposal.json",
    "diff.txt",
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


def _heading_text(block) -> str:
    return blocks_to_markdown([block]).lstrip("#").strip()


def _content_blocks(blocks) -> list:
    """The content region: everything from the page's FIRST heading_1 onward.

    Above it sits template furniture (table of contents, Quick Access, dividers) that this
    stage never reads or rewrites. Quick Access uses a lower heading level by convention;
    if it ever becomes an H1 the anchor cannot be identified, so stop rather than guess."""
    for index, block in enumerate(blocks or []):
        if block.get("type") == "heading_1":
            text = _heading_text(block)
            if _QUICK_ACCESS_MARKER in text:
                raise RuntimeError(
                    f"distribute: the page's first heading_1 is the {text!r} template section — "
                    "the content anchor cannot be identified; fix the page template first"
                )
            return list(blocks[index:])
    return []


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
        if node.provenance == "user":
            mark += " (yours)"
        indent = "  " * depth
        if node.type == "table":
            out.append(f"{indent}{mark} [table]")
            for row in node.children:
                row_mark = f"[{row.id}]" if row.id else "[new]"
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


def _fill_call(prompt, model, *, call, sleep, label, check):
    """One model call, parsed and validated by `check`. Retries transient failures AND a reply
    that is malformed or breaks a guard (claude-p is non-deterministic and usually succeeds on
    retry). A terminal error — auth expiry, usage limit — raises immediately."""
    last = None
    for attempt in range(1, _FILL_ATTEMPTS + 1):
        try:
            return check(call(prompt, model))
        except Exception as exc:  # noqa: BLE001 — classify, then retry or stop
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
                prompt, model, call=call, sleep=sleep, label=label, check=check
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


# The markdown review shows these, and a divider carries no content, so a section holding only
# these can be replaced without deleting anything the reviewer never saw.


def _sections(blocks) -> list:
    """[(heading_block, [content_blocks])] for each H1 in the content region, in page order —
    duplicates included, so a caller that must see every section never loses one."""
    sections = []
    for block in blocks:
        if block.get("type") == "heading_1":
            sections.append((block, []))
        elif sections:
            sections[-1][1].append(block)
    return sections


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
    placed = [(op["item"], items[op["item"]].get("title"), op["op"]) for op in proposal["ops"]]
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
    placed_ids = {op["item"] for op in staged.proposal["ops"]}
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

    if removals:
        trash_blocks(env, removals)
    counts = _write_items(env, page_id, staged, _without(live, set(removals)), version)
    counts["inbox_added"] = bool(counts["placed"]) and add_page_action(env, page_id, "inbox")
    for name in _STAGED_FILES:
        (staged.dir / name).unlink(missing_ok=True)
    log.info("distribute.apply: %s — %s", target, counts)
    return counts


@dataclass(frozen=True)
class RebuildPreview:
    """Read-only summary of what `rebuild` would do for a target. `sections` carries
    `(heading_text, blocks_to_delete)` per H1 section of the content region — the first
    heading_1 itself is kept (emptied), every later one counts as deleted. `blocks_kept` counts
    the dividers and empty paragraphs left in place. `items` carries `(source_id, title,
    status)` with `title` `None` when the item has none, for every item in scope.
    `relations_only` is the subset of `items` (same shape) whose status distribute does not
    own — `rebuild` removes only their relation to the page, leaving status and fields
    untouched. `refused` carries `(heading_text, sorted kinds)` for each section that makes
    `rebuild` refuse. `heading_needs_clearing` is True when the content region's first
    heading_1 (the template anchor) still carries text — a rebuild would empty it even when
    there are no items or blocks to touch."""

    sections: list
    blocks_to_delete: int
    blocks_kept: int
    items: list
    relations_only: list
    refused: list
    heading_needs_clearing: bool


def _is_template_spacing(block) -> bool:
    """Dividers and empty paragraphs belong to the page template, so a rebuild keeps them."""
    btype = block.get("type")
    if btype == "paragraph":
        return not blocks_to_markdown([block]).strip()
    return btype == "divider"


def _rebuild_deletes(region) -> list:
    """Content-region blocks a rebuild deletes: all but the first heading_1 (the template
    anchor, emptied instead) and the template spacing."""
    return [b for b in region[1:] if not _is_template_spacing(b)]


_HEADING_TYPES = {"heading_1", "heading_2", "heading_3"}


def _has_quick_access(block) -> bool:
    """True only for a HEADING carrying the marker — a bullet or paragraph that merely
    mentions "Quick Access" in prose is not the template section and must not refuse."""
    return block.get("type") in _HEADING_TYPES and _QUICK_ACCESS_MARKER in blocks_to_markdown(
        [block]
    )


# Block types the review can show; a rebuild refuses a section holding any other, since it
# would delete what the reviewer never saw.
_SHOWABLE_TYPES = {"heading_2", "heading_3", "bulleted_list_item", "paragraph", "divider"}


def _unshowable_kinds(content) -> list:
    """What in a section the review never showed: unrendered block types, and child blocks
    (sub-bullets, toggle contents) that Notion deletes together with their parent."""
    kinds = []
    for block in content:
        btype = block.get("type")
        if btype not in _SHOWABLE_TYPES and btype not in kinds:
            kinds.append(btype)
    if any(block.get("has_children") for block in content):
        kinds.append("has_children")
    return kinds


def _rebuild_refusals(region) -> list:
    """[(heading_text, sorted kinds)] for each section holding what the markdown review never
    shows, or a `🔗 Quick Access` heading that has strayed into the content region — global-
    constraints.md: that section is never touched, so a rebuild must refuse rather than
    delete it. Checks the H1 itself for children too: deleting it would take them along."""
    refused = []
    for heading, content in _sections(region):
        kinds = _unshowable_kinds(content)
        if heading.get("has_children") and "has_children" not in kinds:
            kinds.append("has_children")
        if any(_has_quick_access(b) for b in [heading, *content]):
            kinds.append("quick_access")
        if kinds:
            refused.append((_heading_text(heading), sorted(kinds)))
    return refused


def refusal_messages(refused) -> list:
    """One or two messages per refused section — the Quick Access refusal is worded
    separately from an unshowable-block-type refusal since they are different problems for
    the user to fix in Notion."""
    messages = []
    for heading, kinds in refused:
        other_kinds = [k for k in kinds if k != "quick_access"]
        if "quick_access" in kinds:
            messages.append(f"section {heading!r} holds the Quick Access section")
        if other_kinds:
            messages.append(
                f"section {heading!r} holds blocks the review cannot show "
                f"({', '.join(other_kinds)})"
            )
    return messages


def _reraise_clearing_failure(target, exc) -> None:
    """Shared wording for either page-step write (block delete, heading clear) failing after
    the item loop has already committed — the same recovery applies to both: nothing else on
    the page was touched, and re-running rebuild picks up where this left off."""
    raise RuntimeError(
        f"distribute.rebuild: failed while clearing {target!r} — items were "
        f"already reset; re-run rebuild to finish: {exc}"
    ) from exc


# Statuses distribute owns: `rebuild` resets these to Tagged. Any other status (Extracted,
# Queued, Failed, Tagged, ...) means distribute never finished with the item, so a stale
# `Knowledge Base` relation is the only thing rebuild touches — the item's own state is left
# for whatever stage actually owns it.
_REBUILD_OWNED_STATUSES = {"Routed", "Distributed", "Misrouted"}


def rebuild_preview(env, *, target) -> RebuildPreview:
    """What `rebuild` would do for `target`. Notion reads only — never writes."""
    page_id = get_knowledge_page(env, target)
    region = _content_blocks(get_page_blocks(env, page_id))
    items = query_items_for_rebuild(env, target, page_id)
    deleted_ids = {b["id"] for b in _rebuild_deletes(region)}
    sections = [
        (
            _heading_text(heading),
            sum(1 for b in [heading, *content] if b["id"] in deleted_ids),
        )
        for heading, content in _sections(region)
    ]
    rows = [(item["source_id"], item.get("title"), item.get("status")) for item in items]
    return RebuildPreview(
        sections=sections,
        blocks_to_delete=len(deleted_ids),
        blocks_kept=sum(1 for b in region if _is_template_spacing(b)),
        items=rows,
        relations_only=[
            row
            for row, item in zip(rows, items)
            if item.get("status") not in _REBUILD_OWNED_STATUSES
        ],
        refused=_rebuild_refusals(region),
        heading_needs_clearing=bool(region) and bool(_heading_text(region[0])),
    )


def rebuild(env, *, target) -> dict:
    """Reset `target` to its template and every item distributed onto it back to Tagged, so
    route and distribute can run again. Destructive on the live page.

    Refuses before any write when the content region holds anything the markdown review
    cannot show (other block types, child blocks, a strayed Quick Access section): a rebuild
    must never delete content the user had no way to see first.

    Items go FIRST, page second: a failure among the items leaves the page untouched and a
    re-run picks up the rest, whereas a page wiped before its items would leave relations
    pointing at removed content. Within one item, the reset runs BEFORE the relation removal:
    if the removal then fails, the item is left Tagged but still related, so a re-run's
    relation-arm query catches it again — reordered the other way, a failed reset after a
    successful removal would drop the item out of scope on re-run.

    Only an item whose status distribute owns (Routed, Distributed, Misrouted) is reset to
    Tagged; any other status is left alone and only unlinked (`relations_only`).

    Because the item loop can run long, the page step re-reads the page and re-runs the
    refusal check on that fresh read before deleting anything — a page edited mid-run is
    caught here rather than blindly cleared.

    Re-running is safe: an already-reset page with no items in scope makes no writes.
    Returns {"items_reset", "relations_removed", "relations_only", "blocks_deleted",
    "heading_cleared", "page_skipped"}."""
    page_id = get_knowledge_page(env, target)
    region = _content_blocks(get_page_blocks(env, page_id))
    items = query_items_for_rebuild(env, target, page_id)

    refused = _rebuild_refusals(region)
    if refused:
        problems = "; ".join(refusal_messages(refused))
        raise RuntimeError(f"distribute.rebuild: {problems} — edit it in Notion first")

    counts = {"items_reset": 0, "relations_removed": 0, "relations_only": 0, "blocks_deleted": 0}
    for item in items:
        if item.get("status") in _REBUILD_OWNED_STATUSES:
            reset_item_to_tagged(env, item["page_id"])
            counts["items_reset"] += 1
            if remove_knowledge_relation(env, item["page_id"], page_id):
                counts["relations_removed"] += 1
        else:
            if remove_knowledge_relation(env, item["page_id"], page_id):
                counts["relations_removed"] += 1
            counts["relations_only"] += 1

    try:
        fresh_region = _content_blocks(get_page_blocks(env, page_id))
    except RuntimeError as exc:
        raise RuntimeError(
            f"distribute.rebuild: {target!r} changed during rebuild — items were already "
            f"reset and nothing on the page was deleted: {exc}"
        ) from exc
    if _rebuild_refusals(fresh_region):
        raise RuntimeError(
            f"distribute.rebuild: {target!r} changed during rebuild — nothing on the page was "
            "deleted (items were already reset; re-running rebuild is safe)"
        )

    heading_cleared = False
    page_skipped = not fresh_region
    if page_skipped:
        log.warning("distribute.rebuild: %s has no heading_1 — page left as is", target)
    else:
        anchor = fresh_region[0]
        delete_ids = [b["id"] for b in _rebuild_deletes(fresh_region)]
        if delete_ids:
            try:
                replace_section_blocks(
                    env,
                    page_id,
                    after_block_id=anchor["id"],
                    delete_block_ids=delete_ids,
                    blocks=[],
                )
            except RuntimeError as exc:
                _reraise_clearing_failure(target, exc)
            counts["blocks_deleted"] = len(delete_ids)
        if _heading_text(anchor):
            try:
                set_heading_text(env, anchor["id"], "")
            except RuntimeError as exc:
                _reraise_clearing_failure(target, exc)
            heading_cleared = True

    _clear_staging(env, target)
    counts["heading_cleared"] = heading_cleared
    counts["page_skipped"] = page_skipped
    log.info("distribute.rebuild: %s — %s", target, counts)
    return counts
