"""A Knowledge page read as a tree of blocks, with the text forms the distribute stage compares."""

import hashlib
import logging
import re
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

_ITEM_LINK = re.compile(r"instagram\.com/(p|reel|tv)/")
_QUICK_ACCESS_MARKER = "Quick Access"
_HEADING_LEVELS = {"heading_1": 1, "heading_2": 2, "heading_3": 3}


@dataclass
class Node:
    id: str | None
    type: str
    rich_text: list
    children: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    provenance: str | None = None  # "isa" | "user" | "template"; None until classified
    # For a block the user wrote and ISA then merged onto: how many leading characters are theirs.
    user_prefix: int | None = None


def _strip_nulls(value):
    if isinstance(value, dict):
        return {k: _strip_nulls(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_strip_nulls(v) for v in value]
    return value


def build_tree(blocks: list) -> list:
    """Nodes from `get_blocks_deep` output. `raw` is the block without its children and with
    every None removed — Notion hands back keys it then refuses on write."""
    nodes = []
    for block in blocks or []:
        raw = _strip_nulls({k: v for k, v in block.items() if k != "children"})
        body = raw.get(raw.get("type"), {})
        rich_text = body.get("rich_text", []) if isinstance(body, dict) else []
        nodes.append(
            Node(
                id=raw.get("id"),
                type=raw.get("type", ""),
                rich_text=rich_text,
                children=build_tree(block.get("children", [])),
                raw=raw,
            )
        )
    return nodes


def content_region(nodes: list) -> list:
    """Everything from the first heading_1 on; the template furniture above it is never read.

    Quick Access is an H3 by convention; as an H1 the content anchor cannot be identified.
    A page with no heading_1 is blank rather than templated, so all of it is the region. A
    top-level entry then lands at its end; one whose `under` or `after` names a block goes there."""
    for index, node in enumerate(nodes):
        if node.type == "heading_1":
            text = plain_text(node)
            if _QUICK_ACCESS_MARKER in text:
                raise RuntimeError(
                    f"knowledge: the page's first heading_1 is the {text!r} template section — "
                    "the content anchor cannot be identified; fix the page template first"
                )
            return list(nodes[index:])
    return list(nodes)


def _span_text(span: dict) -> str:
    if "plain_text" in span:
        return span["plain_text"]
    return (span.get("text") or {}).get("content", "")


def _span_href(span: dict) -> str | None:
    return span.get("href") or ((span.get("text") or {}).get("link") or {}).get("url")


def plain_text(node: Node) -> str:
    return "".join(_span_text(s) for s in node.rich_text)


def item_links(node: Node) -> list:
    """Item-link hrefs in the node's OWN spans (not its children's)."""
    return [h for h in (_span_href(s) for s in node.rich_text) if h and _ITEM_LINK.search(h)]


def _render_spans(spans: list) -> str:
    out = []
    for span in spans:
        text = _span_text(span)
        if (span.get("annotations") or {}).get("bold") and text.strip():
            text = f"**{text}**"
        href = _span_href(span)
        out.append(f"[{text}]({href})" if href else text)
    return "".join(out)


def _render_cells(row: Node) -> str:
    cells = row.raw.get("table_row", {}).get("cells", [])
    return "| " + " | ".join(_render_spans(c) for c in cells) + " |"


def _render_table(node: Node) -> list:
    lines = []
    for index, row in enumerate(node.children):
        lines.append(_render_cells(row))
        if index == 0 and node.raw.get("table", {}).get("has_column_header"):
            width = len(row.raw.get("table_row", {}).get("cells", []))
            lines.append("| " + " | ".join(["---"] * width) + " |")
    return lines


def _render_nodes(nodes: list, depth: int, lines: list) -> None:
    indent = "  " * depth
    number = 0
    for node in nodes:
        number = number + 1 if node.type == "numbered_list_item" else 0
        text = _render_spans(node.rich_text)
        if node.type in _HEADING_LEVELS:
            lines.append("#" * _HEADING_LEVELS[node.type] + " " + text)
        elif node.type == "bulleted_list_item":
            lines.append(f"{indent}- {text}")
        elif node.type == "numbered_list_item":
            lines.append(f"{indent}{number}. {text}")
        elif node.type == "table":
            lines.extend(_render_table(node))
            continue
        elif node.type == "bookmark":
            lines.append(f"[bookmark: {node.raw.get('bookmark', {}).get('url', '')}]")
        elif node.type in ("embed", "image"):
            lines.append(f"[{node.type}]")
        elif node.type == "toggle":
            lines.append(f"{indent}[toggle] {text}")
        elif node.type == "divider":
            lines.append("---")
        else:
            lines.append(f"{indent}{text}")
        _render_nodes(node.children, depth + 1, lines)


def render(nodes: list) -> str:
    """Review text: what the page reads like, one line per block."""
    lines: list = []
    _render_nodes(nodes, 0, lines)
    return "\n".join(lines)


def _merged_text(spans: list) -> tuple:
    """Text plus the link hrefs in order, so a span split changes nothing but a link does."""
    hrefs: list = []
    for span in spans:
        href = _span_href(span)
        if href and (not hrefs or hrefs[-1] != href):
            hrefs.append(href)
    return "".join(_span_text(s) for s in spans), tuple(hrefs)


def normalise(nodes: list) -> list:
    """Comparison form: type, merged text with hrefs, normalised children. Ignores ids, span
    boundaries and list numbering."""
    out = []
    for node in nodes:
        if node.type == "table_row":
            cells = node.raw.get("table_row", {}).get("cells", [])
            payload = tuple(_merged_text(c) for c in cells)
        elif node.type == "bookmark":
            payload = node.raw.get("bookmark", {}).get("url", "")
        else:
            payload = _merged_text(node.rich_text)
        out.append((node.type, payload, normalise(node.children)))
    return out


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def link_key(url: str) -> str | None:
    """`reel/ID` for an Instagram item URL, whatever its host prefix, query or trailing slash."""
    match = re.search(r"instagram\.com/(p|reel|tv)/([^/?#]+)", url or "")
    return f"{match.group(1)}/{match.group(2)}" if match else None


_NON_TEXT_TYPES = frozenset(
    "bookmark embed image file video pdf link_preview child_page child_database synced_block "
    "table_of_contents column_list callout toggle quote code".split()
)
_GLUE = re.compile(r"[🔗🎬·•,|\s]|Watch:")


def _own_link_keys(node: Node) -> set:
    if node.type == "table_row":
        cells = node.raw.get("table_row", {}).get("cells", [])
        spans = [span for cell in cells for span in cell]
    else:
        spans = node.rich_text
    return {k for k in (link_key(_span_href(s)) for s in spans) if k}


def _is_link_only_line(node: Node, page_keys: set) -> bool:
    """A line of nothing but this page's item links and glue: a consolidated sources line."""
    if node.type == "table_row":
        return False
    links = _own_link_keys(node)
    if not links or not links <= page_keys:
        return False
    rest = "".join(_span_text(s) for s in node.rich_text if not _span_href(s))
    return not _GLUE.sub("", rest)


def _matches_entry(node: Node, entry) -> bool:
    text = plain_text(node)
    if entry.kind == "merged" and entry.user_prefix_chars is not None:
        text = text[: entry.user_prefix_chars]
    return text_sha256(text) == entry.sha256


def _mark_isa_subtree(node: Node, user_blocks: dict) -> None:
    for child in node.children:
        if child.id in user_blocks:
            _classify_one(child, set(), user_blocks)
        else:
            child.provenance = "isa"
            _mark_isa_subtree(child, user_blocks)


def _classify_one(node: Node, page_keys: set, user_blocks: dict) -> None:
    entry = user_blocks.get(node.id)
    if entry is not None:
        node.provenance = "user"
        if entry.kind == "merged":
            node.user_prefix = entry.user_prefix_chars
        if not _matches_entry(node, entry):
            log.warning(
                "knowledge guard: block %s (%s) drifted from its guard-file hash",
                node.id,
                node.type,
            )
        _classify_children(node, page_keys, user_blocks)
        return
    if node.type in _NON_TEXT_TYPES:
        node.provenance = "user"
        _classify_children(node, page_keys, user_blocks)
        return
    if _own_link_keys(node) & page_keys:
        node.provenance = "isa"
        _mark_isa_subtree(node, user_blocks)
        return
    node.provenance = "user"
    _classify_children(node, page_keys, user_blocks)
    if node.type == "table" and node.children and all(c.provenance == "isa" for c in node.children):
        node.provenance = "isa"


def _classify_children(node: Node, page_keys: set, user_blocks: dict) -> None:
    _classify_siblings(node.children, page_keys, user_blocks)


def _classify_siblings(nodes: list, page_keys: set, user_blocks: dict) -> None:
    for node in nodes:
        _classify_one(node, page_keys, user_blocks)
    # A heading's section whose sources sit on one consolidated line is ISA's in full.
    section: list = []
    for node in nodes + [None]:
        if node is None or node.type in _HEADING_LEVELS:
            if any(_is_link_only_line(n, page_keys) for n in section):
                for member in section:
                    if (
                        member.id not in user_blocks
                        and member.type not in _NON_TEXT_TYPES
                        and member.type not in ("table", "table_row")
                    ):
                        member.provenance = "isa"
                        _mark_isa_subtree(member, user_blocks)
            section = []
        else:
            section.append(node)


def classify(nodes: list, *, page_item_links: set, user_blocks: dict) -> None:
    """Set `provenance` on every node: "user" unless it is provably ISA's.

    ISA's means it carries an item link belonging to this page (children included), or sits in a
    section whose sources are one consolidated link line. A block the guard file lists is the
    user's even when its text carries such a link; a hash that no longer matches only warns."""
    page_keys = {k for k in (link_key(u) for u in page_item_links) if k}
    _classify_siblings(nodes, page_keys, user_blocks)


def tree_to_json(nodes: list) -> list:
    """The tree as plain dicts, with provenance, for staging between prepare and apply."""
    return [
        {
            "id": n.id,
            "type": n.type,
            "raw": n.raw,
            "provenance": n.provenance,
            "user_prefix": n.user_prefix,
            "children": tree_to_json(n.children),
        }
        for n in nodes
    ]


def tree_from_json(data: list) -> list:
    nodes = []
    for entry in data:
        raw = entry["raw"]
        body = raw.get(entry["type"], {})
        nodes.append(
            Node(
                id=entry["id"],
                type=entry["type"],
                rich_text=body.get("rich_text", []) if isinstance(body, dict) else [],
                children=tree_from_json(entry["children"]),
                raw=raw,
                provenance=entry["provenance"],
                user_prefix=entry["user_prefix"],
            )
        )
    return nodes
