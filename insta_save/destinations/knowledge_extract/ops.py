"""Distribute ops: parse and validate the model's JSON replies, apply them to a block tree in
memory, and build the Notion blocks they place. Nothing here touches Notion."""

import copy
import json

from insta_save.destinations.knowledge_extract import guard
from insta_save.destinations.knowledge_extract.tree import (
    _HEADING_LEVELS,
    Node,
    _own_link_keys,
    _span_href,
    build_tree,
    item_links,
    link_key,
    plain_text,
)

_TEXT_TYPES = frozenset({"paragraph", "bulleted_list_item", "numbered_list_item"})
_PLACEMENT_OPS = frozenset({"add_heading", "add_entry", "add_pointer", "merge_into", "add_row"})
_PLACING_OPS = frozenset({"add_entry", "add_pointer", "merge_into", "add_row"})

# ---- building blocks ------------------------------------------------------------------------


def _span(text: str, *, bold: bool = False, url: str | None = None) -> dict:
    span: dict = {"type": "text", "text": {"content": text}}
    if url:
        span["text"]["link"] = {"url": url}
    if bold:
        span["annotations"] = {"bold": True}
    return span


def _is_watch(item: dict) -> bool:
    link = item.get("ig_link") or ""
    return "/reel/" in link or "/tv/" in link


def _glue(watch: bool) -> list:
    if watch:
        return [_span(" 🎬 "), _span("Watch:", bold=True), _span(" ")]
    return [_span(" 🔗 ")]


def _link_span(item: dict) -> dict:
    return _span(item["title"], url=item["ig_link"])


def _bullet(spans: list, children: list | None = None, kind: str = "bulleted_list_item") -> dict:
    block: dict = {"type": kind, kind: {"rich_text": spans}}
    if children:
        block["children"] = children
    return block


def _point_block(point: dict) -> dict:
    label = point.get("label")
    head = [_span(f"{label}:", bold=True)] if label else []
    if "steps" in point:
        steps = [_bullet([_span(s)], kind="numbered_list_item") for s in point["steps"]]
        return _bullet(head, steps)
    prefix = " " if label else ""
    return _bullet(head + [_span(prefix + point["text"])])


def entry_blocks(item: dict, op: dict) -> dict:
    """One bullet: bold lead, glue and the item link (text = title), the points nested below."""
    spans = [_span(op["lead"], bold=True)] + _glue(bool(op.get("watch"))) + [_link_span(item)]
    return _bullet(spans, [_point_block(p) for p in op.get("points", [])])


def pointer_block(item: dict, op: dict) -> dict:
    return _bullet([_span(op["text"])] + _glue(_is_watch(item)) + [_link_span(item)])


def heading_block(op: dict) -> dict:
    kind = f"heading_{op['level']}"
    return {"type": kind, kind: {"rich_text": [_span(op["text"])]}}


def _row(cells: list) -> dict:
    return {"type": "table_row", "table_row": {"cells": cells}}


def _text_cell(text: str) -> list:
    return [_span(text)] if text else []


def table_block(columns: list, rows_cells: list) -> dict:
    """A table with a header row built from `columns`; each row is a list of cells, each cell a
    list of spans."""
    header = _row([_text_cell(c) for c in columns])
    return {
        "type": "table",
        "table": {"table_width": len(columns), "has_column_header": True, "has_row_header": False},
        "children": [header] + [_row(cells) for cells in rows_cells],
    }


def _ig_row_cells(texts: list, width: int, item: dict) -> list:
    """The model's cells for the first width-1 columns; the last column is the item's link,
    written here and never taken from the model."""
    return [_text_cell(t) for t in texts[: width - 1]] + [[_link_span(item)]]


# ---- parsing --------------------------------------------------------------------------------


def _load_json(text: str) -> dict:
    start = text.find("{")
    if start < 0:
        raise ValueError("reply holds no JSON object")
    # The first object only: a model often adds a closing note, sometimes with braces in it.
    data, _ = json.JSONDecoder().raw_decode(text[start:])
    if not isinstance(data, dict):
        raise ValueError("reply is not a JSON object")
    return data


def _ids(tree: list) -> dict:
    return {n.id: n for n in guard._walk(tree) if n.id}


def _check_target(value, known: set, field: str) -> None:
    if value is not None and value not in known:
        raise ValueError(f"unknown block {value!r} in {field!r}")


def _check_op_shape(op: dict) -> None:
    kind = op["op"]
    if kind == "add_heading":
        if op.get("level") not in (1, 2, 3) or not op.get("text"):
            raise ValueError("add_heading needs a level of 1-3 and text")
    elif kind == "add_entry":
        if not op.get("lead") or not isinstance(op.get("points", []), list):
            raise ValueError("add_entry needs a lead and a list of points")
        for point in op.get("points", []):
            if not isinstance(point, dict) or not ("text" in point or "steps" in point):
                raise ValueError("an entry point needs text or steps")
    elif kind == "add_pointer":
        if not op.get("text"):
            raise ValueError("add_pointer needs text")
    elif kind == "add_row":
        if not isinstance(op.get("cells"), list):
            raise ValueError("add_row needs a list of cells")


def parse_placement(
    text: str, *, tree: list, item_ids: set, widen_tables: frozenset = frozenset()
) -> tuple:
    """`(ops, skipped)` from a placement reply. Raises ValueError, so `fill` retries, on any op
    that could touch what it may not or leave an item unaccounted for."""
    data = _load_json(text)
    ops, skipped = data.get("ops"), data.get("skipped", [])
    if not isinstance(ops, list) or not isinstance(skipped, list):
        raise ValueError("reply needs an 'ops' list and a 'skipped' list")
    known = _ids(tree)
    refs: set = set()
    accounted: set = set()
    for op in ops:
        kind = op.get("op") if isinstance(op, dict) else None
        if kind not in _PLACEMENT_OPS:
            raise ValueError(f"unknown op {kind!r}")
        _check_op_shape(op)
        scope = set(known) | refs
        if kind in ("add_heading", "add_entry", "add_pointer"):
            _check_target(op.get("under"), scope, "under")
            _check_target(op.get("after"), scope, "after")
        if kind == "add_heading" and op.get("ref"):
            refs.add(op["ref"])
        if kind in _PLACING_OPS:
            item = op.get("item")
            if item not in item_ids:
                raise ValueError(f"unknown item {item!r}")
            if item in accounted:
                raise ValueError(f"item {item!r} is placed more than once")
            accounted.add(item)
        if kind == "merge_into":
            _check_merge_target(known, op)
        if kind == "add_row":
            _check_row_target(known, op, widen_tables)
    for entry in skipped:
        if not isinstance(entry, dict) or entry.get("id") not in item_ids:
            raise ValueError("a skipped entry must name a known item id")
        if entry["id"] in accounted:
            raise ValueError(f"item {entry['id']!r} is both placed and skipped")
        accounted.add(entry["id"])
    missing = item_ids - accounted
    if missing:
        raise ValueError(f"items not placed or skipped: {sorted(missing)}")
    return ops, skipped


def _check_merge_target(known: dict, op: dict) -> None:
    target = known.get(op.get("block"))
    if target is None:
        raise ValueError(f"unknown block {op.get('block')!r} in 'block'")
    if target.type not in _TEXT_TYPES or target.provenance not in ("user", "isa"):
        raise ValueError(f"merge_into cannot extend block {op['block']!r} ({target.type})")


def _check_row_target(known: dict, op: dict, widen_tables) -> None:
    table = known.get(op.get("table"))
    if table is None or table.type != "table":
        raise ValueError(f"unknown table {op.get('table')!r}")
    if table.provenance != "isa" and op["table"] not in widen_tables:
        raise ValueError(f"add_row on table {op['table']!r}, which is not ISA's")


def parse_tables(text: str, *, tree: list, widen_tables: set) -> dict:
    """`{"tables": [...], "widen": [...]}` from a table reply, with the same refusals."""
    data = _load_json(text)
    tables, widen = data.get("tables", []), data.get("widen", [])
    if not isinstance(tables, list) or not isinstance(widen, list):
        raise ValueError("reply needs 'tables' and 'widen' lists")
    known = _ids(tree)
    used: set = set()

    def take_entry(entry_id):
        node = known.get(entry_id)
        if node is None:
            raise ValueError(f"unknown block {entry_id!r} in 'from'")
        if node.provenance != "isa" or node.type != "bulleted_list_item":
            raise ValueError(f"block {entry_id!r} is not ISA's entry")
        if not item_links(node):
            raise ValueError(
                f"block {entry_id!r} has no item link: it is a sub-point, so convert the "
                "top-level entry that holds it"
            )
        if entry_id in used:
            raise ValueError(f"entry {entry_id!r} is converted more than once")
        used.add(entry_id)

    def check_cells(cells, columns):
        if not isinstance(cells, list) or len(cells) not in (len(columns) - 1, len(columns)):
            raise ValueError("a row needs a cell per column (the IG link cell is optional)")

    for table in tables:
        _check_target(table.get("under"), set(known), "under")
        _check_target(table.get("after"), set(known), "after")
        columns = table.get("columns")
        if not isinstance(columns, list) or not columns:
            raise ValueError("a table needs columns")
        for row in table.get("rows", []):
            take_entry(row.get("from"))
            check_cells(row.get("cells"), columns)
    for wide in widen:
        old = known.get(wide.get("table"))
        if old is None or old.type != "table" or wide["table"] not in widen_tables:
            raise ValueError(f"table {wide.get('table')!r} is not listed to widen")
        columns = wide.get("columns")
        if not isinstance(columns, list) or not columns:
            raise ValueError("a widened table needs columns")
        old_rows = {r.id for r in old.children}
        for row in wide.get("rows", []):
            if row.get("from_row") is None and row.get("from") is None:
                raise ValueError("a widened row needs from_row or from")
            if row.get("from_row") is not None and row["from_row"] not in old_rows:
                raise ValueError(f"row {row['from_row']!r} is not in table {wide['table']!r}")
            if row.get("from") is not None:
                take_entry(row["from"])
            check_cells(row.get("cells"), columns)
    return {"tables": tables, "widen": widen}


# ---- applying in memory ---------------------------------------------------------------------


def _mark_isa(node: Node) -> Node:
    node.provenance = "isa"
    for child in node.children:
        _mark_isa(child)
    return node


def _to_node(block: dict) -> Node:
    return _mark_isa(build_tree([block])[0])


def _container(tree: list, node: Node):
    """The sibling list that holds `node`, by identity."""
    if any(n is node for n in tree):
        return tree
    for parent in guard._walk(tree):
        if any(n is node for n in parent.children):
            return parent.children
    return None


def _position(siblings: list, node: Node) -> int:
    return next(i for i, n in enumerate(siblings) if n is node)


def _slot(tree: list, under: Node | None, after: Node | None) -> tuple:
    """Where a new node goes: (sibling list, index). Under a heading means in that heading's
    section, which Notion keeps flat among the heading's siblings."""
    if under is None:
        siblings = tree
    elif under.type in _HEADING_LEVELS:
        siblings = _container(tree, under)
    else:
        siblings = under.children
    if after is not None:
        # A model often names a nested child (a point under an entry): file after the entry.
        anchor = next((n for n in siblings if any(m is after for m in guard._walk([n]))), None)
        if anchor is None:
            raise ValueError("'after' is not among the siblings of 'under'")
        return siblings, _position(siblings, anchor) + 1
    if under is not None and under.type in _HEADING_LEVELS:
        level = _HEADING_LEVELS[under.type]
        index = _position(siblings, under) + 1
        while index < len(siblings) and _HEADING_LEVELS.get(siblings[index].type, 99) > level:
            index += 1
        return siblings, index
    return siblings, len(siblings)


def _merge_spans(item: dict, detail: str | None) -> list:
    spans = [_span(f" — {detail}")] if detail else []
    return spans + _glue(_is_watch(item)) + [_link_span(item)]


def _set_rich_text(node: Node, spans: list) -> None:
    node.rich_text = spans
    node.raw.setdefault(node.type, {})["rich_text"] = spans


def _item_for(node: Node, items: dict) -> dict:
    by_key = {link_key(i["ig_link"]): i for i in items.values() if i.get("ig_link")}
    for href in item_links(node):
        if link_key(href) in by_key:
            return by_key[link_key(href)]
    raise ValueError("an entry converted to a row carries no link of a known item")


def apply_placement(tree: list, ops: list, items: dict) -> list:
    """A NEW tree with the ops applied. Existing blocks keep their spans as a prefix: a
    merge only appends."""
    tree = copy.deepcopy(tree)
    known = _ids(tree)
    refs: dict = {}

    def resolve(key):
        return None if key is None else refs.get(key) or known[key]

    for op in ops:
        kind = op["op"]
        if kind == "merge_into":
            target = known[op["block"]]
            if target.provenance == "user" and target.user_prefix is None:
                target.user_prefix = len(plain_text(target))
            _set_rich_text(target, target.rich_text + _merge_spans(items[op["item"]], op["detail"]))
        elif kind == "add_row":
            table = known[op["table"]]
            width = table.raw.get("table", {}).get("table_width") or len(op["cells"]) + 1
            table.children.append(
                _to_node(_row(_ig_row_cells(op["cells"], width, items[op["item"]])))
            )
        else:
            block = {
                "add_heading": lambda: heading_block(op),
                "add_entry": lambda: entry_blocks(items[op.get("item")], op),
                "add_pointer": lambda: pointer_block(items[op.get("item")], op),
            }[kind]()
            node = _to_node(block)
            siblings, index = _slot(tree, resolve(op.get("under")), resolve(op.get("after")))
            siblings.insert(index, node)
            if kind == "add_heading" and op.get("ref"):
                refs[op["ref"]] = node
    return tree


def _remove(tree: list, node: Node) -> None:
    siblings = _container(tree, node)
    siblings.pop(_position(siblings, node))


def _reused_cell(text: str, old_row: Node | None) -> list:
    """The old cell's own spans when the model kept its text, so links in it survive."""
    for cell in (old_row.raw.get("table_row", {}).get("cells", []) if old_row else []):
        if (
            "".join(s.get("plain_text") or s.get("text", {}).get("content", "") for s in cell)
            == text
        ):
            return cell
    return _text_cell(text)


def apply_tables(tree: list, tables: dict, items: dict) -> list:
    """A NEW tree with each converted entry replaced by a row, and each widened table replaced
    in place by its new shape."""
    tree = copy.deepcopy(tree)
    known = _ids(tree)
    for table in tables["tables"]:
        rows, entries = [], []
        for row in table["rows"]:
            entry = known[row["from"]]
            entries.append(entry)
            rows.append(_ig_row_cells(row["cells"], len(table["columns"]), _item_for(entry, items)))
        for entry in entries:
            _remove(tree, entry)
        node = _to_node(table_block(table["columns"], rows))
        siblings, index = _slot(tree, known.get(table.get("under")), known.get(table.get("after")))
        siblings.insert(index, node)
    for wide in tables["widen"]:
        old = known[wide["table"]]
        old_rows = {r.id: r for r in old.children}
        width, rows, provenance = len(wide["columns"]), [], []
        for row in wide["rows"]:
            if row.get("from") is not None:
                entry = known[row["from"]]
                rows.append(_ig_row_cells(row["cells"], width, _item_for(entry, items)))
                provenance.append("isa")
                _remove(tree, entry)
            else:
                old_row = old_rows[row["from_row"]]
                rows.append([_reused_cell(t, old_row) for t in row["cells"][:width]])
                provenance.append(old_row.provenance)
        node = _to_node(table_block(wide["columns"], rows))
        node.provenance = old.provenance
        for new_row, kept in zip(node.children[1:], provenance):
            new_row.provenance = kept
        siblings = _container(tree, old)
        siblings[_position(siblings, old)] = node
    return tree


# ---- checking the result --------------------------------------------------------------------


def _node_text(node: Node) -> str:
    if node.type == "table_row":
        return " ".join(guard._row_cells(node))
    return plain_text(node)


def _subtree_text(node: Node) -> str:
    return "\n".join(_node_text(n) for n in guard._walk([node]))


def _source(item: dict) -> str:
    return "\n".join(filter(None, [item.get("title"), item.get("summary"), item.get("ig_link")]))


def _item_by_key(items: dict, key: str) -> dict | None:
    return next((i for i in items.values() if link_key(i.get("ig_link") or "") == key), None)


def ops_violations(before: list, after: list, *, widen_tables: set, items: dict) -> list:
    """Every reason `after` may not replace `before`: a user block touched, an entry's fact
    lost when it was converted, or a number or URL in new content that its item never states."""
    problems = guard.user_block_violations(before, after, widen_tables=widen_tables)
    old, new = guard._index(before), guard._index(after)
    removed = set(old) - set(new)
    fresh = [n for n in guard._walk(after) if n.id is None]
    new_texts = [_node_text(n) for n in fresh]
    for node_id in sorted(removed):
        node, parent_id, _ = old[node_id]
        if node.provenance != "isa" or parent_id in removed:
            continue
        # "Watch" is the glue word of a reel link, not a fact an entry could lose.
        lost = guard.fact_loss(node, new_texts) - {"Watch"}
        if lost:
            problems.append(
                f"entry {node_id} ({node.type}) lost facts when converted: {sorted(lost)}"
            )
    # What an entry already said was accepted when it was written, so converting it to a row
    # may restate it even where the item's own summary no longer carries it.
    accepted: dict = {}
    for node_id in removed:
        node = old[node_id][0]
        for key in _own_link_keys(node):
            accepted[key] = accepted.get(key, "") + "\n" + _subtree_text(node)
    for node in fresh:
        keys = _own_link_keys(node)
        item = next((i for i in map(lambda k: _item_by_key(items, k), keys) if i), None)
        if item is None:
            continue
        known = "\n".join(accepted.get(k, "") for k in keys)
        invented = guard.ungrounded(_subtree_text(node), _source(item) + known)
        if invented:
            problems.append(
                f"new {node.type} for item {item['source_id']} states ungrounded {sorted(invented)}"
            )
    for node_id, (node, _, _) in new.items():
        before_node = old.get(node_id, (None,))[0]
        if before_node is None or plain_text(node) == plain_text(before_node):
            continue
        tail = plain_text(node)[len(plain_text(before_node)) :]
        added = {link_key(h) for h in item_links(node)} - {
            link_key(h) for h in item_links(before_node)
        }
        item = next((i for i in (_item_by_key(items, k) for k in added) if i), None)
        if item and (invented := guard.ungrounded(tail, _source(item))):
            problems.append(f"merge into {node_id} states ungrounded {sorted(invented)}")
    problems += [
        f"new heading {text!r} has nothing under it" for text in _empty_new_headings(after)
    ]
    return problems


def _empty_new_headings(tree: list) -> list:
    """Text of every heading this run adds that no block sits under before the next heading of
    its own or a higher level. A level-1 heading counts as filled when a sub-heading under it
    holds a block; one whose sub-headings are all empty is empty too."""
    found = []

    def check(siblings: list) -> None:
        for index, node in enumerate(siblings):
            if node.type.startswith("heading") and node.id is None and not node.children:
                level = int(node.type[-1])
                filled = False
                for later in siblings[index + 1 :]:
                    if later.type.startswith("heading"):
                        if int(later.type[-1]) <= level:
                            break
                    else:
                        filled = True
                        break
                if not filled:
                    found.append(plain_text(node))
            check(node.children)

    check(tree)
    return found


# ---- writing to Notion ----------------------------------------------------------------------

_SPAN_LIMIT = 1900  # UTF-16 units; Notion's cap is 2000 and an emoji costs two


def _split_utf16(text: str, limit: int = _SPAN_LIMIT) -> list:
    pieces, current, units = [], [], 0
    for char in text:
        cost = 2 if ord(char) > 0xFFFF else 1
        if units + cost > limit:
            pieces.append("".join(current))
            current, units = [], 0
        current.append(char)
        units += cost
    return pieces + ["".join(current)] if current or not pieces else pieces


def write_spans(spans: list) -> list:
    """Rich text in the shape Notion accepts on write: read-only keys dropped, text split under
    the length cap with its link and annotations carried onto every piece."""
    out = []
    for span in spans:
        if span.get("type", "text") != "text":
            out.append({k: v for k, v in span.items() if k not in ("plain_text", "href")})
            continue
        text = span.get("text") or {}
        content = text.get("content", span.get("plain_text", ""))
        url = _span_href(span)
        for piece in _split_utf16(content):
            written: dict = {"type": "text", "text": {"content": piece}}
            if url:
                written["text"]["link"] = {"url": url}
            if span.get("annotations"):
                written["annotations"] = dict(span["annotations"])
            out.append(written)
    return out


def write_block(node: Node) -> dict:
    """The block as `blocks.children.append` takes it, children nested inside the body."""
    body = dict(node.raw.get(node.type, {}))
    if node.type == "table_row":
        body["cells"] = [write_spans(cell) for cell in body.get("cells", [])]
    elif "rich_text" in body or node.rich_text:
        body["rich_text"] = write_spans(node.rich_text)
    if node.children:
        body["children"] = [write_block(child) for child in node.children]
    return {"type": node.type, node.type: body}
